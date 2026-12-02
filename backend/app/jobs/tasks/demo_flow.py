"""The support-bot flow the demo job runs: classify, look up FAQ & account context, answer.

Its two LLM calls go through the gateway (`execute`) with the trace headers of the trace the flow
started, so the gateway's `llm` spans land in it, under the root span. Each call's span is
written before the flow goes on (`DirectSpans`, not the background recorder): the job's monthly
cap counts the costs on stored spans, so a paid call whose span could not be stored, or never
produced one, ends the flow with `DemoSpendUnrecordedError` and no further provider call. The
flow collects the spans it writes itself — the root `chain` span, the `faq-lookup` retrieval span,
and the `account-lookup` tool span — for the job to ingest.

Traffic varies across releases (`demo-v1`, `demo-v2`), multi-turn session pools, trace metadata
(`plan`, `topic`, `region`), and models (`claude-haiku-5-5` for standard replies,
`claude-sonnet-5-5` for escalated enterprise questions). Popular duplicate-charge billing questions
include the full uncached billing handbook (~2,200 tokens) so Doctor's `cache_opportunity`
detector observes a real repeated uncached prompt pattern on live traffic.
"""

import dataclasses
import json
import random
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.gateway.context import Clock, GatewayContext, GatewayRequest, GatewayResult
from app.gateway.execute import execute
from app.gateway.recorder import DirectSpans
from app.gateway.trace_headers import TraceHeaders
from app.gateway.tracing import new_span_id, new_trace_id, status_message

DEMO_MODEL = "claude-haiku-5-5"
DEMO_ESCALATION_MODEL = "claude-sonnet-5-5"

CATEGORIES = ("billing", "shipping", "account", "other")
PLANS = ("free", "pro", "enterprise")
REGIONS = ("us", "eu", "apac")
RELEASES = ("demo-v1", "demo-v2")

# Six rotating conversation slots per 6-hour UTC bucket so consecutive demo runs form realistic
# multi-turn sessions instead of one-trace sessions.
SESSION_SLOTS_PER_WINDOW = 6
SESSION_WINDOW_HOURS = 6

FAQ: dict[str, str] = {
    "billing": (
        "Invoices are emailed on the 1st of each month. Refunds for annual plans are "
        "prorated and issued within 5 business days to the original payment method."
    ),
    "shipping": (
        "Orders ship within 2 business days. Standard delivery takes 3-5 days; tracking "
        "links are sent by email once the parcel leaves the warehouse."
    ),
    "account": (
        "Passwords can be reset from the sign-in page. Two-factor authentication can be "
        "enabled under Settings → Security. Accounts can be deleted from Settings → Account."
    ),
    "other": "For anything else, our support team replies within one business day.",
}

POPULAR_BILLING_QUESTION = "I was charged twice this month, can I get one of the payments back?"

QUESTIONS = (
    POPULAR_BILLING_QUESTION,
    "When will my order arrive? I ordered it on Monday.",
    "How do I turn on two-factor authentication?",
    "Do you have an office in Berlin I could visit?",
    "I cancelled my annual plan halfway through. Do I get anything back?",
    "My tracking link doesn't work yet, is that normal?",
    "I forgot my password and can't log in.",
    "Can we move our enterprise workspace to EU data residency and get a VAT invoice?",
    "Our procurement team needs a W-9 and net-30 billing on our annual renewal.",
)

ESCALATED_QUESTIONS = frozenset(
    {
        "Can we move our enterprise workspace to EU data residency and get a VAT invoice?",
        "Our procurement team needs a W-9 and net-30 billing on our annual renewal.",
    }
)

CLASSIFY_SYSTEM = (
    "Classify the customer's support question into exactly one category: "
    "billing, shipping, account or other. Reply with the category word only."
)
ANSWER_SYSTEM = (
    "You are a concise, friendly support agent. Answer the customer in at most three "
    "sentences using only the FAQ entry provided. If it does not cover the question, "
    "say a human will follow up."
)
ANSWER_SYSTEM_V2 = (
    "You are a friendly, concise support agent. Answer the customer in at most two sentences, "
    "using only the FAQ entry provided and putting the answer first. Do not add facts the "
    "entry does not contain. If the entry does not cover the question, say in one sentence "
    "that a human will follow up."
)

# Realistic billing handbook (>2,000 tokens when combined with the answer prompt) intentionally
# sent without prompt caching on repeated duplicate-charge questions so Doctor's
# `cache_opportunity` detector fires genuinely on real traffic.
_HANDBOOK_SECTIONS = (
    (
        "Section 1 — Monthly & Annual Subscription Billing",
        "Monthly plans renew on the calendar day the subscription started, billed in USD to the "
        "primary payment method on file. Annual plans are billed upfront for twelve consecutive "
        "months with a two-month discount compared to monthly billing. Receipts and PDF invoices "
        "are emailed automatically on the first of each month to every billing contact listed "
        "under Organization Settings → Billing. Customers can download historical invoices from "
        "the past thirty-six months at any time without contacting support. When a workspace adds "
        "billable seats mid-cycle, the incremental seat charge is prorated to the remaining days "
        "of the active billing period and consolidated onto the next scheduled invoice rather "
        "than triggering separate micro-charges throughout the month.",
    ),
    (
        "Section 2 — Duplicate Charges, Authorization Holds, and Disputes",
        "If a customer reports being charged twice in the same billing period, first distinguish "
        "between a pending card authorization hold and two settled charges. Authorization holds "
        "appear when a customer retries a declined card or updates a billing address and drop off "
        "automatically within three to five business days depending on the issuing bank. When two "
        "settled charges exist for the same invoice period and workspace, issue a full refund for "
        "the duplicate charge immediately without requiring manager escalation. Refunds return to "
        "the original payment method within five business days; bank-transfer refunds in SEPA or "
        "ACH rails may take up to seven business days to appear on the customer statement. Always "
        "confirm the last four digits of the card and the invoice number in the follow-up reply.",
    ),
    (
        "Section 3 — Annual Plan Cancellations & Prorated Refunds",
        "Customers who cancel an annual subscription mid-term retain full workspace access until "
        "the end of their current paid month unless they request immediate termination. Prorated "
        "refunds for unused whole months remaining on an annual commitment are calculated from "
        "the date of the cancellation request and returned to the original payment method within "
        "five business days. Promotional credits, partner vouchers, and one-time onboarding fees "
        "are non-refundable once applied to an invoice. Downgrading from Enterprise to Pro takes "
        "effect at the next renewal boundary so audit retention, SSO configuration, and custom "
        "rate limits are not disrupted unexpectedly during active production workloads.",
    ),
    (
        "Section 4 — Taxes, VAT, GST, and Procurement Documentation",
        "Applicable sales tax, European Union VAT, UK VAT, and regional GST are calculated "
        "automatically from the billing address and verified tax registration number stored on "
        "the organization profile. Reverse-charge VAT applies automatically for valid EU VAT "
        "numbers outside the supplier jurisdiction; retroactive VAT adjustments can be issued via "
        "a credit note within sixty days of the original invoice date. Standard procurement forms "
        "including a signed W-9, certificate of tax residency, SOC 2 Type II summary letter, and "
        "vendor onboarding questionnaires are available for Pro and Enterprise accounts. Net-30 "
        "invoicing via wire transfer or ACH is available on annual contracts above five thousand "
        "dollars; smaller subscriptions settle automatically by credit card or SEPA Direct Debit.",
    ),
    (
        "Section 5 — Failed Payments, Dunning Grace Periods, and Reactivation",
        "When an automatic renewal fails due to an expired card, insufficient funds, or an issuer "
        "fraud block, the billing engine retries the charge on days one, three, seven, and "
        "fourteen while emailing the organization owner and billing contacts after each attempt. "
        "Active telemetry ingestion and gateway traffic are never interrupted during the fourteen-"
        "day dunning grace period so production applications remain unaffected while finance teams "
        "update payment details. If the invoice remains unpaid after day fourteen, the workspace "
        "transitions to read-only grace mode for an additional fourteen days before retention "
        "cleanup resumes. Updating the card immediately clears the past-due status and triggers "
        "an instant retry without losing any stored traces, datasets, or prompt versions.",
    ),
    (
        "Section 6 — Usage Overages, Spend Alerts, and Cost Controls",
        "Workspace administrators can configure daily and monthly spend budgets with either "
        "notification-only alerts or hard gateway blocking thresholds. Notification budgets emit "
        "webhook, Slack, PagerDuty, or email alerts at fifty percent, eighty percent, and one "
        "hundred percent of the configured cap without interrupting live API traffic. Hard block "
        "budgets enforce spend limits at the gateway boundary and return HTTP 402 with a clear "
        "machine-readable error code once exhausted. Customers reconciling provider invoices "
        "against Spanlight telemetry can connect Anthropic or OpenAI billing APIs or upload "
        "monthly CSV statements under Settings → Billing Sources to inspect model-level variance.",
    ),
    (
        "Section 7 — Security, Access Verification, and Escalation SLA",
        "Support agents must never request full credit card numbers, CVV codes, bank routing "
        "passwords, or API secret keys in chat or email threads. Before modifying billing "
        "contacts, issuing credit notes above five hundred dollars, or transferring a subscription "
        "between organizations, verify that the requester holds the Owner or Admin role on the "
        "target workspace. Standard billing questions receive a first response within four "
        "business hours; duplicate charges, locked accounts, and Enterprise procurement requests "
        "are prioritized with a one-hour target response time during business hours across US and "
        "European time zones.",
    ),
)

BILLING_HANDBOOK_SYSTEM = (
    f"{ANSWER_SYSTEM_V2}\n\n"
    "Reference internal billing handbook (follow strictly; keep customer answer concise):\n"
    + "\n\n".join(
        f"## {title}\n{body}\n"
        f"Operational checklist for {title}: verify workspace slug, invoice period, currency "
        f"(USD), settlement status, applicable regional tax rules, payment rail timing, and "
        f"required audit trail notes before closing the ticket. Escalate any exception outside "
        f"documented policy thresholds to the billing operations queue with the invoice ID, "
        f"customer organization ID, and timestamp of the customer's initial report."
        for title, body in _HANDBOOK_SECTIONS * 2
    )
)


class DemoCallError(Exception):
    """A demo LLM call that did not succeed. The message is the gateway span's status line."""


class DemoBudgetBlockedError(DemoCallError):
    """A demo LLM call that a firing project `block` budget stopped before the provider."""


class DemoSpendUnrecordedError(Exception):
    """A demo LLM call's span was not stored, so its cost escapes the monthly cap."""


@dataclass(frozen=True)
class DemoTurn:
    """Parameters of one support-bot run: question, model choice, release, session and metadata."""

    question: str
    release: str = "demo-v2"
    plan: str = "pro"
    region: str = "us"
    session_id: str | None = None
    user_id: str | None = None
    answer_model: str = DEMO_MODEL
    use_handbook: bool = False


def pick_demo_turn(now: datetime, rng: random.Random | None = None) -> DemoTurn:
    """Choose a realistic demo turn for `now`.

    ~35% of turns ask the popular duplicate-charge question with the uncached billing handbook on
    `claude-haiku-5-5` (so Doctor's `cache_opportunity` detector fires naturally over a 24 h
    window). Escalated enterprise questions (~20%) route the answer call to `claude-sonnet-5-5`.
    Releases split 25% `demo-v1` / 75% `demo-v2`, and session IDs reuse a 6-slot rotating window
    every 6 hours so Sessions shows real multi-turn conversations.
    """
    choice = rng if rng is not None else random.SystemRandom()
    roll = choice.random()
    if roll < 0.35:
        question = POPULAR_BILLING_QUESTION
        use_handbook = True
        answer_model = DEMO_MODEL
        release = "demo-v2"
        plan = choice.choice(("pro", "enterprise"))
    else:
        question = choice.choice(QUESTIONS)
        use_handbook = False
        escalated = question in ESCALATED_QUESTIONS
        answer_model = DEMO_ESCALATION_MODEL if escalated else DEMO_MODEL
        release = "demo-v1" if choice.random() < 0.25 else "demo-v2"
        plan = "enterprise" if escalated else choice.choice(PLANS)

    region = choice.choice(REGIONS)
    bucket = now.hour // SESSION_WINDOW_HOURS
    slot = choice.randrange(SESSION_SLOTS_PER_WINDOW)
    session_id = f"demo-{now:%Y%m%d}-{bucket}-{slot:02d}"
    user_id = f"visitor-{choice.randrange(50):02d}"
    return DemoTurn(
        question=question,
        release=release,
        plan=plan,
        region=region,
        session_id=session_id,
        user_id=user_id,
        answer_model=answer_model,
        use_handbook=use_handbook,
    )


@dataclass
class FlowRecorder:
    """Collects the native-format spans of one support-bot trace that the job writes itself.

    The LLM spans are not here: the gateway writes them, into the same trace.
    """

    question: str
    release: str = "demo-v2"
    plan: str = "pro"
    region: str = "us"
    trace_id: str = field(default_factory=new_trace_id)
    session_id: str = field(default_factory=lambda: f"demo-{secrets.token_hex(4)}")
    user_id: str = field(default_factory=lambda: f"visitor-{secrets.randbelow(50):02d}")
    spans: list[dict[str, Any]] = field(default_factory=list)
    tags: list[str] = field(default_factory=lambda: ["demo"])
    topic: str | None = None
    llm_calls: int = 0
    error: Exception | None = None

    def metadata(self) -> dict[str, str]:
        data = {"plan": self.plan, "region": self.region}
        if self.topic is not None:
            data["topic"] = self.topic
        return data

    def trace_fields(self) -> dict[str, Any]:
        return {
            "name": "support-bot",
            "environment": "demo",
            "release": self.release,
            "user_id": self.user_id,
            "session_id": self.session_id,
            "tags": list(self.tags),
            "metadata": self.metadata(),
        }

    def trace_headers(self, parent_span_id: str) -> TraceHeaders:
        """What joins a gateway call to this trace, under `parent_span_id`."""
        return TraceHeaders(
            trace_id=self.trace_id,
            parent_span_id=parent_span_id,
            session_id=self.session_id,
            user_id=self.user_id,
            tags=list(self.tags),
            release=self.release,
            metadata=self.metadata(),
            trace_name="support-bot",
        )

    def add(self, span: dict[str, Any]) -> None:
        self.spans.append({**span, "trace_id": self.trace_id, "trace": self.trace_fields()})


def _iso(moment: datetime) -> str:
    return moment.isoformat()


def answer_text(result: GatewayResult) -> str | None:
    """The text of a successful Anthropic Messages answer; None for anything else."""
    if result.error is not None or result.status != 200 or result.body is None:
        return None
    try:
        message = json.loads(result.body)
    except ValueError:
        return None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return None
    return "".join(
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ).strip()


async def _call_claude(
    gateway: GatewayContext,
    spans: DirectSpans,
    flow: FlowRecorder,
    *,
    parent_span_id: str,
    model: str,
    system: str,
    user_content: str,
    max_tokens: int,
) -> str | None:
    """One Messages call through the gateway; the answer's text, or None (and `flow.error`)."""
    request = GatewayRequest(
        surface="messages",
        body={
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user_content}],
        },
        stream=False,
        trace=flow.trace_headers(parent_span_id),
    )
    flow.llm_calls += 1
    result = await execute(request, gateway)
    if not await spans.write(gateway, require_span=True):
        flow.error = DemoSpendUnrecordedError(
            f"the span of demo call {flow.llm_calls} was not stored"
        )
        return None
    text = answer_text(result)
    if text is None:
        reason = status_message(result) or f"{result.status} unreadable answer"
        flow.error = (DemoBudgetBlockedError if result.budget is not None else DemoCallError)(
            reason
        )
    return text


def _answer_system(turn: DemoTurn) -> str:
    if turn.use_handbook:
        return BILLING_HANDBOOK_SYSTEM
    return ANSWER_SYSTEM if turn.release == "demo-v1" else ANSWER_SYSTEM_V2


async def run_support_flow(
    gateway: GatewayContext, question_or_turn: str | DemoTurn
) -> FlowRecorder:
    turn = (
        DemoTurn(question=question_or_turn)
        if isinstance(question_or_turn, str)
        else question_or_turn
    )
    spans = DirectSpans()
    gateway = dataclasses.replace(gateway, span_sink=spans)
    flow_kwargs: dict[str, Any] = {
        "question": turn.question,
        "release": turn.release,
        "plan": turn.plan,
        "region": turn.region,
    }
    if turn.session_id is not None:
        flow_kwargs["session_id"] = turn.session_id
    if turn.user_id is not None:
        flow_kwargs["user_id"] = turn.user_id
    flow = FlowRecorder(**flow_kwargs)
    root_span_id = new_span_id()
    started = gateway.clock()
    answer: str | None = None

    classification = await _call_claude(
        gateway,
        spans,
        flow,
        parent_span_id=root_span_id,
        model=DEMO_MODEL,
        system=CLASSIFY_SYSTEM,
        user_content=turn.question,
        max_tokens=10,
    )
    if classification is not None:
        word = classification.lower().strip(" .")
        category = word if word in CATEGORIES else "other"
        flow.topic = category
        flow.tags.append(category)

        faq_entry = _faq_lookup(flow, root_span_id, category, gateway.clock)
        if category in ("billing", "shipping", "account"):
            _account_lookup(flow, root_span_id, category, gateway.clock)
        answer = await _call_claude(
            gateway,
            spans,
            flow,
            parent_span_id=root_span_id,
            model=turn.answer_model,
            system=_answer_system(turn),
            user_content=f"FAQ entry:\n{faq_entry}\n\nCustomer question:\n{turn.question}",
            max_tokens=300,
        )

    flow.add(_root_span(flow, root_span_id, started, gateway.clock(), answer))
    return flow


def _faq_lookup(flow: FlowRecorder, root_span_id: str, category: str, clock: Clock) -> str:
    """The FAQ entry for `category`, recorded as the `faq-lookup` retrieval span."""
    started = clock()
    entry = FAQ[category]
    flow.add(
        {
            "span_id": new_span_id(),
            "parent_span_id": root_span_id,
            "name": "faq-lookup",
            "kind": "retrieval",
            "status": "ok",
            "start_time": _iso(started),
            "end_time": _iso(clock()),
            "input": {"category": category},
            "output": {"entry": entry},
        }
    )
    return entry


def _account_lookup(flow: FlowRecorder, root_span_id: str, category: str, clock: Clock) -> None:
    """Record a local `account-lookup` tool span with the customer's plan and region."""
    started = clock()
    flow.add(
        {
            "span_id": new_span_id(),
            "parent_span_id": root_span_id,
            "name": "account-lookup",
            "kind": "tool",
            "status": "ok",
            "start_time": _iso(started),
            "end_time": _iso(clock()),
            "input": {"user_id": flow.user_id, "category": category},
            "output": {"plan": flow.plan, "region": flow.region, "status": "active"},
        }
    )


def _root_span(
    flow: FlowRecorder, root_span_id: str, started: datetime, ended: datetime, answer: str | None
) -> dict[str, Any]:
    root: dict[str, Any] = {
        "span_id": root_span_id,
        "name": "support-bot",
        "kind": "chain",
        "status": "error" if flow.error else "ok",
        "start_time": _iso(started),
        "end_time": _iso(ended),
        "input": {"question": flow.question},
        "output": {"answer": answer} if answer is not None else None,
    }
    if flow.error is not None:
        root["status_message"] = f"{type(flow.error).__name__}: {flow.error}"
    return root
