"""Idempotent seeder for the public demo workspace (`spanlight demo seed-workspace`).

Fills every feature area of the `demo` / `support-bot` project through each domain's own service
(so RLS, validation and audit logs match production):

- Promoted metadata keys (`plan`, `topic`, `region`) for Cost → Spend (Attribution)
- Threshold & anomaly alert rules (no channels) for Monitor → Alerts
- Notification-only budgets (never `block`, so demo traffic is never stopped) for Cost → Budgets
- Zero-cost heuristic evaluator (`response_length`) for Evaluate → Evaluators
- Score configs (`failure_category`, `helpful`, `tone`), annotation queue (`support-triage`),
  enabled nightly review policy, and initial pending + reviewed items for Evaluate → Review
- Secondary gateway route (`support-resilient`), Lab fault profiles (`anthropic-429-burst`,
  `anthropic-overloaded-529`), `demo-lab` key and 3 zero-cost fault-injected Lab calls (without
  modifying the `demo` route or `demo` key that `demo_traffic.makes_one_call` checks)
- CSV billing source (`Anthropic monthly invoice (CSV)`) populated from real `cost_rollups_daily`
  rows for Cost → Reconciliation
- Two real Playground comparison runs (`claude-haiku-5-5` vs `claude-sonnet-5-5`, <$0.005 one-time)
  so the Playground page's trace link opens real runs

Also provides `purge_demo_errors` to delete historical `DemoCallError` traces (for example after an
expired API key outage) without touching Lab faulted calls, then rebuild affected rollups.
"""

from __future__ import annotations

import csv
import dataclasses
import io
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import structlog
from sqlalchemy import delete, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.alerts import rules_service as alert_rules
from app.alerts.rule_spec import RuleSpec
from app.alerts.types import Comparator
from app.annotations import queries as annotation_queries
from app.annotations import service as annotation_service
from app.annotations.schemas import CompletedScore, Completion, ItemsIn, QueueSpec
from app.api.schemas.billing_sources import BillingSourceCreate
from app.budgets import service as budgets
from app.budgets.schemas import BudgetSpec
from app.budgets.types import BudgetAction, BudgetPeriod, BudgetScope
from app.config import Settings
from app.db.models import (
    AlertRule,
    AnnotationQueue,
    AuditAction,
    Budget,
    FaultProfile,
    FaultScenario,
    GatewayKey,
    GatewayRoute,
    Project,
    ProviderCredential,
    Span,
    Trace,
)
from app.db.rls import bind_project
from app.evals import service as evaluators
from app.evals.config import EvaluatorSpec, HeuristicEvaluatorConfig
from app.evals.evaluators.heuristic import LengthRule
from app.evals.service import Actor
from app.gateway import fault_service, key_service, route_service
from app.gateway.budget import BudgetGuard
from app.gateway.cache import GatewayCache, PostgresGatewayCache
from app.gateway.context import GatewayRequest, context_for_key
from app.gateway.execute import execute as gateway_execute
from app.gateway.fault_schemas import FaultProfileCreate
from app.gateway.key_context import load_key_context
from app.gateway.key_schemas import GatewayKeyCreate, GatewayKeyUpdate
from app.gateway.recorder import DirectSpans
from app.gateway.route_config import FallbackPolicy, RetryPolicy, RouteConfig, Target
from app.gateway.trace_headers import TraceHeaders
from app.jobs.tasks.demo_flow import (
    ANSWER_SYSTEM_V2,
    DEMO_ESCALATION_MODEL,
    DEMO_MODEL,
    FAQ,
    POPULAR_BILLING_QUESTION,
)
from app.playground import service as playground_service
from app.playground.schemas import MessagesSource, Params, PlaygroundConfig
from app.prompts.schemas import ChatMessageIn
from app.reconciliation import queries as billing_queries
from app.reconciliation import service as billing_service
from app.reconciliation import source_actions as billing_actions
from app.reconciliation.csv_import import CSV_COLUMNS
from app.reconciliation.rollups import refresh_cost_rollups
from app.reconciliation.types import CostRollupRow
from app.review import queries as review_queries
from app.review import service as review_service
from app.review.schemas import ReviewPolicyIn
from app.rollups.compute import DAY, ceil_hour, compute_rollups, floor_hour
from app.scores import configs as score_configs
from app.scores import queries as score_queries
from app.scores.failure_category import (
    DEFAULT_CATEGORIES,
    FAILURE_CATEGORY_SCORE,
    FailureCategoriesIn,
    create_failure_category_config,
    failure_category_config,
)
from app.scores.schemas import ScoreConfigSpec
from app.scores.types import ScoreDataType
from app.services import demo_evals_data as evals_data
from app.services.audit import record_audit
from app.services.demo import DemoWorkspace

logger = structlog.get_logger(__name__)

PROMOTED_KEYS: tuple[str, ...] = ("plan", "topic", "region")
HEURISTIC_EVALUATOR_NAME = "response_length"
REVIEW_QUEUE_NAME = "support-triage"
RESILIENT_ROUTE_NAME = "support-resilient"
LAB_KEY_NAME = "demo-lab"
LAB_PROFILE_RATE_LIMIT = "anthropic-429-burst"
LAB_PROFILE_OVERLOADED = "anthropic-overloaded-529"
CSV_SOURCE_NAME = "Anthropic monthly invoice (CSV)"
LAB_CALL_COUNT = 3
QUEUE_SEED_LIMIT = 20
QUEUE_REVIEW_LIMIT = 8
RECONCILIATION_DAYS = 7


@dataclass(frozen=True)
class WorkspaceSeedReport:
    """Summary of what `seed_demo_workspace` created or ran. Empty means already seeded."""

    created: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    queue_items_added: int = 0
    queue_items_completed: int = 0
    lab_calls: int = 0
    reconciliation_lines: int = 0
    playground_runs: int = 0

    @property
    def already_seeded(self) -> bool:
        return not (
            self.created
            or self.queue_items_added
            or self.queue_items_completed
            or self.lab_calls
            or self.reconciliation_lines
            or self.playground_runs
        )


@dataclass(frozen=True)
class PurgeErrorsReport:
    """How many demo error traces/spans were removed and how many rollup rows were rebuilt."""

    traces_deleted: int
    spans_deleted: int
    rollup_rows_rebuilt: int


@dataclass(frozen=True)
class _InProcessServices:
    """Minimal `GatewayServices` for in-process Lab & Playground calls during seeding."""

    http: httpx.AsyncClient
    sessions: async_sessionmaker[AsyncSession]
    settings: Settings
    budget_guard: BudgetGuard
    cache: GatewayCache = field(default_factory=PostgresGatewayCache)


async def seed_demo_workspace(
    session_factory: async_sessionmaker[AsyncSession],
    workspace: DemoWorkspace,
    settings: Settings,
    *,
    http: httpx.AsyncClient,
    budget_guard: BudgetGuard,
    now: datetime,
    run_playground: bool = True,
) -> WorkspaceSeedReport:
    """Seed all non-eval demo workspace features idempotently.

    Uses separate short transactions where needed (for example before outbound Playground calls or
    after CSV uploads so rollup refreshes commit cleanly).
    """
    created: list[str] = []
    skipped: list[str] = []
    queue_added = 0
    queue_completed = 0
    lab_calls = 0
    reconciliation_lines = 0
    playground_runs = 0

    async with session_factory() as db:
        await bind_project(db, workspace.project.id)
        await _seed_promoted_keys(db, workspace, created)
        await _seed_alerts(db, workspace, created, now)
        await _seed_budgets(db, workspace, created, now)
        await _seed_heuristic_evaluator(db, workspace, created, now)
        queue_added, queue_completed = await _seed_review(db, workspace, created, now)
        credential = await evals_data.anthropic_credential(db, workspace.org.id)
        lab_key_id: uuid.UUID | None = None
        if credential is not None:
            lab_key_id = await _seed_gateway_showcase(db, workspace, credential, created, now)
        else:
            skipped.append("gateway_showcase:no_anthropic_credential")
        await db.commit()

    services = _InProcessServices(
        http=http,
        sessions=session_factory,
        settings=settings,
        budget_guard=budget_guard,
    )

    if lab_key_id is not None:
        lab_calls = await _seed_lab_calls(session_factory, workspace, lab_key_id, services, now)

    reconciliation_lines = await _seed_reconciliation(
        session_factory, workspace, settings, http, created, skipped, now
    )

    if run_playground:
        playground_runs = await _seed_playground(
            session_factory, workspace, settings, services, skipped, now
        )

    return WorkspaceSeedReport(
        created=created,
        skipped=skipped,
        queue_items_added=queue_added,
        queue_items_completed=queue_completed,
        lab_calls=lab_calls,
        reconciliation_lines=reconciliation_lines,
        playground_runs=playground_runs,
    )


async def _seed_promoted_keys(
    db: AsyncSession, workspace: DemoWorkspace, created: list[str]
) -> None:
    project = await db.get(Project, workspace.project.id)
    if project is None:
        return
    existing = list(project.promoted_metadata_keys)
    wanted = list(dict.fromkeys([*existing, *PROMOTED_KEYS]))
    if wanted == existing:
        return
    project.promoted_metadata_keys = wanted
    await db.flush()
    await record_audit(
        db,
        org_id=workspace.org.id,
        actor_user_id=workspace.user.id,
        action=AuditAction.PROJECT_UPDATE,
        target_type="project",
        target_id=workspace.project.id,
        metadata={"promoted_metadata_keys": wanted},
    )
    created.append("promoted_metadata_keys")


def _demo_alert_specs() -> list[RuleSpec]:
    gt = Comparator.GT.value
    return [
        RuleSpec.model_validate(
            {
                "name": "Error rate above 5 %",
                "kind": "threshold",
                "metric": "error_rate",
                "comparator": gt,
                "threshold": "0.05",
                "window_minutes": 60,
                "filters": {"environment": "demo"},
            }
        ),
        RuleSpec.model_validate(
            {
                "name": "p95 latency above 6 s",
                "kind": "threshold",
                "metric": "p95_ms",
                "comparator": gt,
                "threshold": "6000",
                "window_minutes": 60,
                "filters": {"environment": "demo"},
            }
        ),
        RuleSpec.model_validate(
            {
                "name": "Daily spend above $0.50",
                "kind": "threshold",
                "metric": "cost_usd",
                "comparator": gt,
                "threshold": "0.50",
                "window_minutes": 1440,
                "filters": {},
            }
        ),
        RuleSpec.model_validate(
            {
                "name": "Latency anomaly",
                "kind": "anomaly",
                "metric": "p95_ms",
                "comparator": gt,
                "window_minutes": 60,
                "baseline_windows": 12,
                "sensitivity": "3.0",
                "filters": {"environment": "demo"},
            }
        ),
    ]


async def _seed_alerts(
    db: AsyncSession, workspace: DemoWorkspace, created: list[str], now: datetime
) -> None:
    existing = set(
        (
            await db.scalars(
                select(AlertRule.name).where(AlertRule.project_id == workspace.project.id)
            )
        ).all()
    )
    for spec in _demo_alert_specs():
        if spec.name in existing:
            continue
        await alert_rules.create_rule(
            db, workspace.org.id, workspace.project.id, workspace.user.id, spec, now=now
        )
        created.append(f"alert_rule:{spec.name}")


def _demo_budget_specs() -> list[BudgetSpec]:
    # Always `notify` only on the demo project: a firing `block` budget stops demo_traffic.
    return [
        BudgetSpec(
            name="Monthly demo budget",
            scope=BudgetScope.PROJECT,
            period=BudgetPeriod.MONTHLY,
            amount_usd=Decimal("3.50"),
            action=BudgetAction.NOTIFY,
        ),
        BudgetSpec(
            name="Daily spend guardrail",
            scope=BudgetScope.PROJECT,
            period=BudgetPeriod.DAILY,
            amount_usd=Decimal("0.25"),
            action=BudgetAction.NOTIFY,
        ),
    ]


async def _seed_budgets(
    db: AsyncSession, workspace: DemoWorkspace, created: list[str], now: datetime
) -> None:
    existing = set(
        (
            await db.scalars(select(Budget.name).where(Budget.project_id == workspace.project.id))
        ).all()
    )
    for spec in _demo_budget_specs():
        if spec.name in existing:
            continue
        await budgets.create_budget(
            db, workspace.org.id, workspace.project.id, workspace.user.id, spec, now=now
        )
        created.append(f"budget:{spec.name}")


async def _seed_heuristic_evaluator(
    db: AsyncSession, workspace: DemoWorkspace, created: list[str], now: datetime
) -> None:
    existing = await evals_data.named_evaluator(db, workspace.project.id, HEURISTIC_EVALUATOR_NAME)
    if existing is not None:
        return
    actor = Actor(org_id=workspace.org.id, user_id=workspace.user.id, ip=None)
    spec = EvaluatorSpec(
        name=HEURISTIC_EVALUATOR_NAME,
        config=HeuristicEvaluatorConfig(
            kind="heuristic",
            check=LengthRule(rule="length", target="output", unit="words"),
        ),
        sampling_rate=Decimal("1.00"),
    )
    await evaluators.create_evaluator(db, workspace.project.id, actor, spec, now=now)
    created.append(f"evaluator:{HEURISTIC_EVALUATOR_NAME}")


async def _seed_review(
    db: AsyncSession, workspace: DemoWorkspace, created: list[str], now: datetime
) -> tuple[int, int]:
    org_id, project_id, actor_id = workspace.org.id, workspace.project.id, workspace.user.id

    failure_cfg = await failure_category_config(db, project_id)
    if failure_cfg is None:
        failure_cfg = await create_failure_category_config(
            db,
            org_id,
            project_id,
            actor_id,
            FailureCategoriesIn(categories=list(DEFAULT_CATEGORIES)),
            now=now,
        )
        created.append(f"score_config:{FAILURE_CATEGORY_SCORE}")

    existing_configs = await score_queries.configs_by_name(db, project_id, ["helpful", "tone"])
    helpful_cfg = existing_configs.get("helpful")
    if helpful_cfg is None:
        helpful_cfg = await score_configs.create_config(
            db,
            org_id,
            project_id,
            actor_id,
            ScoreConfigSpec(name="helpful", data_type=ScoreDataType.BOOLEAN),
            now=now,
        )
        created.append("score_config:helpful")

    tone_cfg = existing_configs.get("tone")
    if tone_cfg is None:
        tone_cfg = await score_configs.create_config(
            db,
            org_id,
            project_id,
            actor_id,
            ScoreConfigSpec(name="tone", data_type=ScoreDataType.NUMERIC, min_value=1, max_value=5),
            now=now,
        )
        created.append("score_config:tone")

    queue = await db.scalar(
        select(AnnotationQueue).where(
            AnnotationQueue.project_id == project_id,
            AnnotationQueue.name == REVIEW_QUEUE_NAME,
        )
    )
    if queue is None:
        queue = await annotation_service.create_queue(
            db,
            org_id,
            project_id,
            actor_id,
            QueueSpec(
                name=REVIEW_QUEUE_NAME,
                instructions=(
                    "Check that the support reply follows the FAQ entry, stays concise, "
                    "and picks the right failure category when anything looks off."
                ),
                score_config_ids=[failure_cfg.id, helpful_cfg.id, tone_cfg.id],
            ),
            now=now,
        )
        created.append(f"annotation_queue:{REVIEW_QUEUE_NAME}")

    if await review_queries.get_policy(db, project_id) is None:
        await review_service.put_policy(
            db,
            org_id,
            project_id,
            actor_id,
            ReviewPolicyIn(
                queue_id=queue.id,
                enabled=True,
                random_rate=Decimal("0.05"),
                include_errors=True,
                include_cost_outliers=True,
                include_doctor_findings=True,
                daily_cap=20,
            ),
            now=now,
        )
        created.append("review_policy")

    if await annotation_queries.count_items(db, queue.id) > 0:
        return 0, 0

    trace_ids = list(
        (
            await db.scalars(
                select(Trace.trace_id)
                .where(
                    Trace.project_id == project_id,
                    Trace.environment == "demo",
                    Trace.error_count == 0,
                )
                .order_by(Trace.started_at.desc(), Trace.trace_id)
                .limit(QUEUE_SEED_LIMIT)
            )
        ).all()
    )
    if not trace_ids:
        return 0, 0

    added, _ = await annotation_service.add_items(
        db, project_id, queue.id, ItemsIn(trace_ids=trace_ids)
    )
    to_complete = min(QUEUE_REVIEW_LIMIT, max(0, added // 2))
    completed = 0
    # Mix mostly clean passes with two minor review findings so Failing Spans has real bars.
    review_templates: tuple[tuple[str, float, float, str], ...] = (
        ("none", 1.0, 5.0, "Accurate and directly answered from the FAQ."),
        ("none", 1.0, 5.0, "Clear, friendly, and within two sentences."),
        ("none", 1.0, 4.0, "Correct policy cited; tone is helpful."),
        ("too_slow", 1.0, 4.0, "Answer is right, but latency was noticeable."),
        ("none", 1.0, 5.0, "Concise reply with no fabricated details."),
        ("format", 0.0, 3.0, "Slightly verbose compared to v2 prompt instructions."),
        ("none", 1.0, 5.0, "Clean escalation handoff."),
        ("none", 1.0, 4.0, "Matched expected policy wording."),
    )
    for idx in range(to_complete):
        item = await annotation_service.claim_next(db, project_id, queue.id, actor_id, now=now)
        if item is None:
            break
        category, helpful_val, tone_val, comment = review_templates[idx % len(review_templates)]
        await annotation_service.complete_item(
            db,
            project_id,
            queue.id,
            item.id,
            actor_id,
            Completion(
                scores=[
                    CompletedScore(
                        name=FAILURE_CATEGORY_SCORE, string_value=category, comment=comment
                    ),
                    CompletedScore(name="helpful", value=helpful_val),
                    CompletedScore(name="tone", value=tone_val),
                ]
            ),
            now=now,
        )
        completed += 1
    return added, completed


async def _seed_gateway_showcase(
    db: AsyncSession,
    workspace: DemoWorkspace,
    credential: ProviderCredential,
    created: list[str],
    now: datetime,
) -> uuid.UUID:
    """Create showcase route, Lab fault profiles and `demo-lab` key. Never touches `demo`."""
    org_id, project_id, actor_id = workspace.org.id, workspace.project.id, workspace.user.id

    resilient_route = await db.scalar(
        select(GatewayRoute).where(
            GatewayRoute.project_id == project_id, GatewayRoute.name == RESILIENT_ROUTE_NAME
        )
    )
    if resilient_route is None:
        resilient_route = await route_service.create_route(
            db,
            org_id,
            project_id,
            actor_id,
            RESILIENT_ROUTE_NAME,
            RouteConfig(
                targets=[Target(credential_id=credential.id)],
                retry=RetryPolicy(max_attempts=2),
                fallback=FallbackPolicy(on=[]),
                timeout_ms=20_000,
            ),
            now=now,
        )
        created.append(f"gateway_route:{RESILIENT_ROUTE_NAME}")

    profiles_by_name = {
        profile.name: profile
        for profile in (
            await db.scalars(select(FaultProfile).where(FaultProfile.project_id == project_id))
        ).all()
    }

    rate_limit_profile = profiles_by_name.get(LAB_PROFILE_RATE_LIMIT)
    if rate_limit_profile is None:
        rate_limit_profile = await fault_service.create_profile(
            db,
            org_id,
            project_id,
            actor_id,
            FaultProfileCreate.model_validate(
                {
                    "name": LAB_PROFILE_RATE_LIMIT,
                    "scenario": FaultScenario.RATE_LIMITED,
                    "params": {"retry_after_s": 2},
                    "probability": 1.0,
                    "enabled": True,
                }
            ),
            now=now,
        )
        created.append(f"fault_profile:{LAB_PROFILE_RATE_LIMIT}")

    if LAB_PROFILE_OVERLOADED not in profiles_by_name:
        await fault_service.create_profile(
            db,
            org_id,
            project_id,
            actor_id,
            FaultProfileCreate.model_validate(
                {
                    "name": LAB_PROFILE_OVERLOADED,
                    "scenario": FaultScenario.PROVIDER_5XX,
                    "params": {"status": 529},
                    "probability": 1.0,
                    "enabled": True,
                }
            ),
            now=now,
        )
        created.append(f"fault_profile:{LAB_PROFILE_OVERLOADED}")

    lab_key = await db.scalar(
        select(GatewayKey).where(
            GatewayKey.project_id == project_id,
            GatewayKey.name == LAB_KEY_NAME,
            GatewayKey.revoked_at.is_(None),
        )
    )
    if lab_key is None:
        lab_key, _ = await key_service.create_key(
            db,
            org_id,
            project_id,
            actor_id,
            GatewayKeyCreate(
                name=LAB_KEY_NAME,
                route_id=resilient_route.id,
                environment="staging",
                default_tags=["demo", "lab"],
            ),
            now=now,
        )
        lab_key = await key_service.update_key(
            db,
            org_id,
            project_id,
            lab_key.id,
            actor_id,
            GatewayKeyUpdate(fault_profile_id=rate_limit_profile.id),
        )
        created.append(f"gateway_key:{LAB_KEY_NAME}")
    elif lab_key.fault_profile_id is None:
        lab_key = await key_service.update_key(
            db,
            org_id,
            project_id,
            lab_key.id,
            actor_id,
            GatewayKeyUpdate(fault_profile_id=rate_limit_profile.id),
        )
    return lab_key.id


async def _seed_lab_calls(
    session_factory: async_sessionmaker[AsyncSession],
    workspace: DemoWorkspace,
    lab_key_id: uuid.UUID,
    services: _InProcessServices,
    now: datetime,
) -> int:
    """Send 3 zero-cost faulted calls through `demo-lab` (`apply_before` short-circuits 429)."""
    async with session_factory() as db:
        await bind_project(db, workspace.project.id)
        existing_lab_spans = int(
            await db.scalar(
                select(func.count())
                .select_from(Span)
                .where(
                    Span.project_id == workspace.project.id,
                    Span.attributes["spanlight.fault.scenario"].is_not(None),
                )
            )
            or 0
        )
        if existing_lab_spans > 0:
            return 0
        lab_key = await db.get(GatewayKey, lab_key_id)
        if lab_key is None or lab_key.fault_profile_id is None:
            return 0
        key_context = await load_key_context(db, lab_key)
        if key_context is None or key_context.fault_profile is None:
            return 0

    calls_made = 0
    for idx in range(LAB_CALL_COUNT):
        spans = DirectSpans()
        gw = dataclasses.replace(
            context_for_key(key_context, services, clock=lambda: now), span_sink=spans
        )
        request = GatewayRequest(
            surface="messages",
            body={
                "model": DEMO_MODEL,
                "max_tokens": 64,
                "messages": [
                    {
                        "role": "user",
                        "content": f"Lab chaos drill #{idx + 1}: check rate-limit backoff.",
                    }
                ],
            },
            stream=False,
            trace=TraceHeaders(
                user_id="lab-drill",
                tags=["demo", "lab"],
                release="demo-v2",
                trace_name="lab-chaos-drill",
            ),
        )
        await gateway_execute(request, gw)
        if await spans.write(gw, require_span=True):
            calls_made += 1
    return calls_made


async def _seed_reconciliation(
    session_factory: async_sessionmaker[AsyncSession],
    workspace: DemoWorkspace,
    settings: Settings,
    http: httpx.AsyncClient,
    created: list[str],
    skipped: list[str],
    now: datetime,
) -> int:
    """Create a CSV billing source and upload lines derived from real daily cost rollups."""
    today = now.astimezone(UTC).date()
    days = [today - timedelta(days=offset) for offset in range(RECONCILIATION_DAYS - 1, -1, -1)]
    first_day, end_day = days[0], today + timedelta(days=1)

    async with session_factory() as db:
        await bind_project(db, workspace.project.id)
        await refresh_cost_rollups(db, workspace.project.id, days)
        await db.commit()

    async with session_factory() as db:
        sources = await billing_queries.sources_for_org(db, workspace.org.id)
        source = next((s for s in sources if s.name == CSV_SOURCE_NAME), None)
        if source is None:
            source = await billing_service.create_source(
                db,
                workspace.org.id,
                workspace.user.id,
                BillingSourceCreate(
                    kind="csv_upload",
                    name=CSV_SOURCE_NAME,
                    provider="anthropic",
                    project_ids=[workspace.project.id],
                ),
                settings=settings,
                http=http,
                now=now,
            )
            created.append(f"billing_source:{CSV_SOURCE_NAME}")
            await db.commit()
        source_id = source.id
        already_uploaded = source.last_success_at is not None

    if already_uploaded:
        return 0

    async with session_factory() as db:
        await bind_project(db, workspace.project.id)
        rollups = await billing_queries.rollup_rows_for_project_window(
            db, workspace.project.id, first_day, end_day
        )

    anthropic_rows = [
        row
        for row in rollups
        if (row.provider_canonical or row.provider) == "anthropic"
        and row.cost_usd is not None
        and row.cost_usd > 0
    ]
    if not anthropic_rows:
        skipped.append("reconciliation_csv:no_priced_rollups")
        return 0

    csv_bytes = _build_reconciliation_csv(anthropic_rows)
    async with session_factory() as db:
        source_obj = await billing_actions.csv_source(db, workspace.org.id, source_id)
        uploaded = await billing_actions.upload_csv(
            db, source_obj, csv_bytes, workspace.user.id, now=now
        )
        await db.commit()
    async with session_factory() as db:
        await billing_actions.refresh_upload_rollups(db, uploaded)
    return uploaded.lines_upserted


def _build_reconciliation_csv(rows: list[CostRollupRow]) -> bytes:
    """Render §8.4 CSV lines matching the demo project's real daily Anthropic cost rollups."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(CSV_COLUMNS))
    writer.writeheader()
    oldest_day: date = min(row.day for row in rows)
    for row in rows:
        if row.cost_usd is None:
            continue
        amount: Decimal = row.cost_usd
        # Introduce a small realistic +1.5% invoice variance on the oldest day so variance badges
        # are visible alongside exact matches on the other days.
        if row.day == oldest_day and amount >= Decimal("0.0001"):
            amount = (amount * Decimal("1.015")).quantize(Decimal("0.00000001"))
        else:
            amount = amount.quantize(Decimal("0.00000001"))
        model_name = row.model_pattern or row.model or DEMO_MODEL
        tokens = (
            row.uncached_input_tokens
            + row.cache_read_tokens
            + row.cache_write_5m_tokens
            + row.cache_write_1h_tokens
            + row.output_tokens
        )
        writer.writerow(
            {
                "day": row.day.isoformat(),
                "provider": "anthropic",
                "line_kind": "tokens",
                "amount_usd": format(amount, "f"),
                "model": model_name,
                "token_type": "input",
                "service_tier": row.service_tier or "",
                "quantity": str(max(1, tokens)),
                "description": f"Anthropic {model_name} demo usage",
                "provider_scope": "",
            }
        )
    return buf.getvalue().encode("utf-8")


async def _seed_playground(
    session_factory: async_sessionmaker[AsyncSession],
    workspace: DemoWorkspace,
    settings: Settings,
    services: _InProcessServices,
    skipped: list[str],
    now: datetime,
) -> int:
    """Run two real Playground comparison calls if the `playground` environment has no traces."""
    if not settings.is_crypto_configured:
        skipped.append("playground:no_crypto")
        return 0
    async with session_factory() as db:
        await bind_project(db, workspace.project.id)
        existing = int(
            await db.scalar(
                select(func.count())
                .select_from(Trace)
                .where(
                    Trace.project_id == workspace.project.id,
                    Trace.environment == playground_service.ENVIRONMENT,
                )
            )
            or 0
        )
        if existing > 0:
            return 0
        credential = await evals_data.anthropic_credential(db, workspace.org.id)
        if credential is None:
            skipped.append("playground:no_anthropic_credential")
            return 0
        project = await db.get(Project, workspace.project.id)
        if project is None:
            return 0
        source = MessagesSource(
            messages=[
                ChatMessageIn(role="system", content=ANSWER_SYSTEM_V2),
                ChatMessageIn(
                    role="user",
                    content=(
                        f"FAQ entry:\n{FAQ['billing']}\n\n"
                        f"Customer question:\n{POPULAR_BILLING_QUESTION}"
                    ),
                ),
            ]
        )
        configs = [
            PlaygroundConfig(
                credential_id=credential.id,
                model=DEMO_MODEL,
                params=Params(max_tokens=150),
                source=source,
            ),
            PlaygroundConfig(
                credential_id=credential.id,
                model=DEMO_ESCALATION_MODEL,
                params=Params(max_tokens=150),
                source=source,
            ),
        ]
        results = await playground_service.run(
            db,
            services,
            project,
            workspace.user.id,
            configs,
            clock=lambda: now,
        )
    return sum(1 for result in results if result.trace_id is not None)


async def purge_demo_errors(
    db: AsyncSession,
    workspace: DemoWorkspace,
    *,
    since: datetime | None = None,
    before: datetime | None = None,
) -> PurgeErrorsReport:
    """Remove failed `demo` environment traces (e.g. expired API key errors) and rebuild rollups.

    Leaves Lab fault-injected calls (`staging` environment / `spanlight.fault.scenario`) untouched.
    The caller commits.
    """
    project_id = workspace.project.id
    await bind_project(db, project_id)

    has_lab_fault = exists(
        select(1).where(
            Span.project_id == Trace.project_id,
            Span.trace_id == Trace.trace_id,
            Span.attributes["spanlight.fault.scenario"].is_not(None),
        )
    )
    query = select(Trace.trace_id, Trace.started_at).where(
        Trace.project_id == project_id,
        Trace.environment == "demo",
        Trace.error_count > 0,
        ~has_lab_fault,
    )
    if since is not None:
        query = query.where(Trace.started_at >= since)
    if before is not None:
        query = query.where(Trace.started_at < before)

    rows = (await db.execute(query)).all()
    if not rows:
        return PurgeErrorsReport(traces_deleted=0, spans_deleted=0, rollup_rows_rebuilt=0)

    trace_ids = [row.trace_id for row in rows]
    earliest = min(row.started_at for row in rows)
    latest = max(row.started_at for row in rows)

    # Clear spans first, then traces (mirrors retention cleanup under RLS).
    span_res = await db.execute(
        delete(Span).where(Span.project_id == project_id, Span.trace_id.in_(trace_ids))
    )
    trace_res = await db.execute(
        delete(Trace).where(Trace.project_id == project_id, Trace.trace_id.in_(trace_ids))
    )
    # Rebuild span, trace and error hourly rollups day-by-day over the purged window (including
    # hours that now have zero spans left), plus daily cost rollups.
    range_start = floor_hour(earliest)
    range_end = ceil_hour(latest + timedelta(microseconds=1))
    rollup_rows = 0
    chunk_start = range_start
    while chunk_start < range_end:
        chunk_end = min(range_end, chunk_start + DAY)
        rollup_rows += await compute_rollups(db, project_id, chunk_start, chunk_end)
        chunk_start = chunk_end

    affected_days: list[date] = []
    cursor = earliest.astimezone(UTC).date()
    end_date = latest.astimezone(UTC).date()
    while cursor <= end_date:
        affected_days.append(cursor)
        cursor += timedelta(days=1)
    await refresh_cost_rollups(db, project_id, affected_days)

    spans_deleted = int(getattr(span_res, "rowcount", 0) or 0)
    traces_deleted = int(getattr(trace_res, "rowcount", 0) or 0)
    logger.info(
        "demo_errors_purged",
        traces_deleted=traces_deleted,
        spans_deleted=spans_deleted,
        rollup_rows_rebuilt=rollup_rows,
    )
    return PurgeErrorsReport(
        traces_deleted=traces_deleted,
        spans_deleted=spans_deleted,
        rollup_rows_rebuilt=rollup_rows,
    )
