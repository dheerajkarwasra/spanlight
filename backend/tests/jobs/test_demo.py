"""The public demo: visitor sessions and the real-traffic demo job.

The demo job is exercised through the real in-process gateway on a mock
upstream transport (no network, no spend), so the request, response parsing,
span writing and usage recording are the production code paths.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.budgets.guard import get_budget_guard
from app.config import Settings
from app.db.models import (
    AlertRule,
    AnnotationQueue,
    AnnotationQueueItem,
    BillingSource,
    Budget,
    Evaluator,
    FaultProfile,
    GatewayKey,
    GatewayRoute,
    ReviewPolicy,
    Span,
    Trace,
)
from app.db.rls import bind_project, bypass_rls
from app.gateway.http import build_http_client
from app.ingest.pipeline import IngestTarget, ingest_spans
from app.jobs.outcome import JobOutcome
from app.jobs.tasks import TASKS, demo_traffic, seed_demo_evals, seed_demo_workspace
from app.jobs.tasks.demo_flow import (
    DEMO_ESCALATION_MODEL,
    DEMO_MODEL,
    POPULAR_BILLING_QUESTION,
    DemoTurn,
    pick_demo_turn,
)
from app.main import create_app
from app.services.demo import ensure_demo_workspace
from app.services.demo_evals import NoAnthropicCredentialError
from app.services.demo_workspace_seed import purge_demo_errors
from app.services.demo_workspace_seed import seed_demo_workspace as run_workspace_seed
from tests.gateway_support import FakeProvider, ManualClock, public_resolver
from tests.helpers import new_trace_id, span
from tests.jobs.demo_support import (
    RUN_COST,
    TIGHT_CAP,
    anthropic_reply,
    keyed,
    run_context,
    script_flow,
)

SessionFactory = async_sessionmaker[AsyncSession]


async def test_demo_session_is_read_only_viewer(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/demo/session")
    assert response.status_code == 200
    me = (await client.get("/api/v1/auth/me")).json()
    (membership,) = me["memberships"]
    assert membership["role"] == "viewer"
    assert membership["org"]["is_demo"] is True

    org_id = membership["org"]["id"]
    projects = (await client.get(f"/api/v1/orgs/{org_id}/projects")).json()
    csrf = {"X-CSRF-Token": client.cookies["spl_csrf"]}
    create_key = await client.post(
        f"/api/v1/projects/{projects[0]['id']}/keys", json={"name": "x"}, headers=csrf
    )
    assert create_key.status_code == 403


async def test_demo_session_expires_within_an_hour(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/demo/session")
    cookie = response.headers["set-cookie"]
    assert "Max-Age=3600" in cookie


async def test_demo_session_rate_limited_per_ip(client: httpx.AsyncClient) -> None:
    statuses = [(await client.post("/api/v1/demo/session")).status_code for _ in range(11)]
    assert statuses == [200] * 10 + [429]


async def test_demo_session_404_when_disabled(settings: Settings) -> None:
    disabled = settings.model_copy(update={"demo_enabled": False})
    app = create_app(disabled)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"Origin": "http://testserver"},
    ) as client:
        assert (await client.post("/api/v1/demo/session")).status_code == 404
    await app.state.engine.dispose()


async def _span_count(session_factory: SessionFactory) -> int:
    async with session_factory() as db:
        await bypass_rls(db)
        return int(await db.scalar(select(func.count()).select_from(Span)) or 0)


async def test_demo_traffic_skips_without_api_key(
    session_factory: SessionFactory, settings: Settings
) -> None:
    context = await run_context(session_factory, settings)  # settings has no key
    await demo_traffic.run_demo_traffic(context, {})
    assert await _span_count(session_factory) == 0


async def test_demo_traffic_records_real_usage(
    session_factory: SessionFactory,
    settings: Settings,
    demo_provider: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script_flow(demo_provider)
    turn = DemoTurn(
        question=POPULAR_BILLING_QUESTION,
        release="demo-v2",
        plan="enterprise",
        region="eu",
        session_id="demo-20261202-0-01",
        user_id="visitor-07",
        answer_model=DEMO_MODEL,
    )
    monkeypatch.setattr(demo_traffic, "pick_demo_turn", lambda _now: turn)
    outcome = await demo_traffic.run_demo_traffic(
        await run_context(session_factory, keyed(settings)), {}
    )

    assert outcome is JobOutcome.OK
    assert [request.json["model"] for request in demo_provider.requests] == [DEMO_MODEL] * 2
    assert {request.url for request in demo_provider.requests} == {
        "https://api.anthropic.com/v1/messages"
    }
    async with session_factory() as db:
        await bypass_rls(db)
        spans = (await db.scalars(select(Span).order_by(Span.started_at))).all()
        trace = (await db.scalars(select(Trace))).one()

    by_name = {span.name: span for span in spans if span.kind.value != "llm"}
    assert set(by_name) == {"support-bot", "faq-lookup", "account-lookup"}
    root = by_name["support-bot"]
    assert by_name["faq-lookup"].kind.value == "retrieval"
    assert by_name["account-lookup"].kind.value == "tool"
    assert by_name["faq-lookup"].parent_span_id == root.span_id
    assert by_name["account-lookup"].parent_span_id == root.span_id
    # The two LLM calls went through the gateway, which wrote their spans into the same trace.
    classify, answer = [span for span in spans if span.kind.value == "llm"]
    assert [classify.name, answer.name] == [f"messages {DEMO_MODEL}"] * 2
    assert classify.parent_span_id == answer.parent_span_id == root.span_id
    assert {span.trace_id for span in spans} == {root.trace_id}
    assert (classify.input_tokens, classify.output_tokens) == (40, 1)
    assert (answer.input_tokens, answer.output_tokens) == (120, 18)
    assert answer.model == DEMO_MODEL
    # 120 * $0.10 + 18 * $0.50 per 1M tokens
    assert answer.cost_usd == Decimal("0.00002100")
    assert trace.environment == "demo" and "billing" in trace.tags
    assert trace.release == "demo-v2"
    assert trace.session_id == "demo-20261202-0-01"
    assert trace.metadata_ == {"plan": "enterprise", "region": "eu", "topic": "billing"}
    # classify: 40 * $0.10 + 1 * $0.50; answer: 120 * $0.10 + 18 * $0.50 (per 1M tokens)
    assert trace.cost_usd == RUN_COST


async def test_demo_traffic_respects_monthly_budget(
    session_factory: SessionFactory,
    settings: Settings,
    demo_provider: FakeProvider,
    app_clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script_flow(demo_provider)
    monkeypatch.setattr(
        demo_traffic,
        "pick_demo_turn",
        lambda _now: DemoTurn(question=POPULAR_BILLING_QUESTION, answer_model=DEMO_MODEL),
    )
    keyed_settings = keyed(settings, demo_monthly_budget_usd=TIGHT_CAP)
    first = await demo_traffic.run_demo_traffic(
        await run_context(session_factory, keyed_settings, app_clock), {}
    )
    assert first is JobOutcome.OK
    assert await _span_count(session_factory) == 5  # root + retrieval + tool + 2 LLM spans

    second = await demo_traffic.run_demo_traffic(
        await run_context(session_factory, keyed_settings, app_clock), {}
    )
    assert second is JobOutcome.SKIPPED_BUDGET
    assert await _span_count(session_factory) == 5  # budget reached: skipped, no API calls
    assert len(demo_provider.requests) == 2


def test_pick_demo_turn_covers_releases_models_handbook_and_session_pool() -> None:
    import random  # noqa: PLC0415

    now = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    rng = random.Random(42)  # noqa: S311 - deterministic test seed
    turns = [pick_demo_turn(now, rng=rng) for _ in range(200)]
    assert {t.release for t in turns} == {"demo-v1", "demo-v2"}
    assert {t.answer_model for t in turns} == {DEMO_MODEL, DEMO_ESCALATION_MODEL}
    assert any(t.use_handbook for t in turns)
    # Rotating pool creates repeated session IDs (multi-turn conversations).
    assert len({t.session_id for t in turns}) <= 6


async def test_seed_demo_workspace_is_idempotent_and_populates_all_features(
    session_factory: SessionFactory,
    settings: Settings,
    demo_provider: FakeProvider,
    app_clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert TASKS["seed_demo_workspace"] is seed_demo_workspace.run_seed_demo_workspace
    assert TASKS["purge_demo_errors"] is seed_demo_workspace.run_purge_demo_errors

    configured = keyed(settings)
    monkeypatch.setattr(
        demo_traffic,
        "pick_demo_turn",
        lambda _now: DemoTurn(question=POPULAR_BILLING_QUESTION, answer_model=DEMO_MODEL),
    )
    # Seed 4 real demo traces first so review queue, CSV reconciliation and gateway exist.
    for _ in range(4):
        script_flow(demo_provider)
        assert (
            await demo_traffic.run_demo_traffic(
                await run_context(session_factory, configured, app_clock), {}
            )
            is JobOutcome.OK
        )

    # Reply to the 2 live Playground comparison calls (Haiku 5.5 + Sonnet 5.5).
    demo_provider.reply_json(anthropic_reply("Haiku reply.", 80, 10, model=DEMO_MODEL))
    demo_provider.reply_json(anthropic_reply("Sonnet reply.", 80, 12, model=DEMO_ESCALATION_MODEL))

    async with session_factory() as db:
        workspace = await ensure_demo_workspace(db)
        await db.commit()

    async with build_http_client(
        configured, transport=demo_provider, resolver=public_resolver
    ) as http:
        first = await run_workspace_seed(
            session_factory,
            workspace,
            configured,
            http=http,
            budget_guard=get_budget_guard(configured),
            now=app_clock.wall(),
            run_playground=True,
        )
        second = await run_workspace_seed(
            session_factory,
            workspace,
            configured,
            http=http,
            budget_guard=get_budget_guard(configured),
            now=app_clock.wall(),
            run_playground=True,
        )

    assert not first.already_seeded
    assert first.queue_items_added == 4
    assert first.queue_items_completed == 2
    assert first.lab_calls == 3
    assert first.reconciliation_lines >= 1
    assert first.playground_runs == 2
    assert second.already_seeded

    # Demo traffic must still run cleanly (makes_one_call + notify-only budgets).
    script_flow(demo_provider)
    assert (
        await demo_traffic.run_demo_traffic(
            await run_context(session_factory, configured, app_clock), {}
        )
        is JobOutcome.OK
    )

    async with session_factory() as db:
        await bind_project(db, workspace.project.id)
        assert int(await db.scalar(select(func.count()).select_from(AlertRule)) or 0) >= 4
        assert int(await db.scalar(select(func.count()).select_from(Budget)) or 0) == 2
        assert int(await db.scalar(select(func.count()).select_from(Evaluator)) or 0) == 1
        assert int(await db.scalar(select(func.count()).select_from(AnnotationQueue)) or 0) == 1
        assert int(await db.scalar(select(func.count()).select_from(AnnotationQueueItem)) or 0) == 4
        assert int(await db.scalar(select(func.count()).select_from(ReviewPolicy)) or 0) == 1
        assert int(await db.scalar(select(func.count()).select_from(FaultProfile)) or 0) == 2
        assert int(await db.scalar(select(func.count()).select_from(GatewayRoute)) or 0) == 2
        assert int(await db.scalar(select(func.count()).select_from(GatewayKey)) or 0) == 2
        assert int(await db.scalar(select(func.count()).select_from(BillingSource)) or 0) == 1


async def test_purge_demo_errors_removes_only_non_lab_demo_errors(
    session_factory: SessionFactory, app_clock: ManualClock
) -> None:
    now = app_clock.wall()
    async with session_factory() as db:
        workspace = await ensure_demo_workspace(db)
        target = IngestTarget(
            project_id=workspace.project.id, capture_payloads=True, org_id=workspace.org.id
        )
        ok_trace = new_trace_id()
        err_trace = new_trace_id()
        lab_trace = new_trace_id()
        await ingest_spans(
            db,
            target,
            [
                span(
                    trace_id=ok_trace,
                    start=now - timedelta(minutes=10),
                    trace={"environment": "demo"},
                    status="ok",
                ),
                span(
                    trace_id=err_trace,
                    start=now - timedelta(minutes=5),
                    trace={"environment": "demo"},
                    status="error",
                    status_message="DemoCallError: 401 authentication_error",
                ),
                span(
                    trace_id=lab_trace,
                    start=now - timedelta(minutes=3),
                    trace={"environment": "demo"},
                    status="error",
                    attributes={"spanlight.fault.scenario": "rate_limited"},
                ),
            ],
            now=now,
        )
        await db.commit()

    async with session_factory() as db:
        workspace = await ensure_demo_workspace(db)
        report = await purge_demo_errors(db, workspace)
        await db.commit()

    assert report.traces_deleted == 1
    assert report.spans_deleted == 1

    async with session_factory() as db:
        await bind_project(db, workspace.project.id)
        traces = (
            await db.scalars(select(Trace).where(Trace.project_id == workspace.project.id))
        ).all()
        remaining = {row.trace_id for row in traces}
    assert remaining == {ok_trace, lab_trace}


async def test_demo_workspace_is_idempotent(session_factory: SessionFactory) -> None:
    async with session_factory() as db:
        first = await ensure_demo_workspace(db)
        second = await ensure_demo_workspace(db)
        await db.commit()
    assert first.project.id == second.project.id
    assert first.user.id == second.user.id


async def test_seed_demo_evals_job_is_registered() -> None:
    assert TASKS["seed_demo_evals"] is seed_demo_evals.run_seed_demo_evals


async def test_seed_demo_evals_job_fails_without_the_demo_credential(
    session_factory: SessionFactory, settings: Settings
) -> None:
    # No ANTHROPIC_API_KEY in the test settings, so the demo org never got its credential: the
    # job fails (the worker stores the reason on the job) and writes nothing.
    async with session_factory() as db:
        await ensure_demo_workspace(db)
        await db.commit()
    context = await run_context(session_factory, settings)
    with pytest.raises(NoAnthropicCredentialError):
        await seed_demo_evals.run_seed_demo_evals(context, {})
