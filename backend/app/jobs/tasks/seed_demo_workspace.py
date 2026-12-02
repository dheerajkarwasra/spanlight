"""One-off worker jobs for seeding the public demo workspace and purging expired-key errors.

For a hosted demo on Railway where running a CLI command inside a container is not practical,
queue either job directly in Postgres:

    INSERT INTO jobs (kind, max_attempts) VALUES ('purge_demo_errors', 1);
    INSERT INTO jobs (kind, max_attempts) VALUES ('seed_demo_workspace', 1);

Neither job is scheduled automatically. Both run under a 45 s limit (below the worker's 50 s
task timeout) so any failure is recorded cleanly in `jobs.last_error`.
"""

import asyncio
from datetime import UTC, datetime
from typing import Any

import structlog

from app.budgets.guard import get_budget_guard
from app.gateway.http import build_http_client
from app.jobs.context import TaskContext

logger = structlog.get_logger(__name__)

SEED_DEMO_WORKSPACE_JOB = "seed_demo_workspace"
PURGE_DEMO_ERRORS_JOB = "purge_demo_errors"
SEED_WORKSPACE_TIMEOUT_S = 45


def _parse_optional_iso(payload: dict[str, Any], key: str) -> datetime | None:
    raw = payload.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"{key} must be an ISO-8601 timestamp string")
    parsed = datetime.fromisoformat(raw)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


async def run_seed_demo_workspace(context: TaskContext, payload: dict[str, Any]) -> None:
    from app.services.demo import ensure_demo_workspace  # noqa: PLC0415
    from app.services.demo_workspace_seed import seed_demo_workspace  # noqa: PLC0415

    run_playground = bool(payload.get("run_playground", True))
    now = context.clock()
    async with asyncio.timeout(SEED_WORKSPACE_TIMEOUT_S):
        async with context.session_factory() as db:
            workspace = await ensure_demo_workspace(db)
            await db.commit()
        async with build_http_client(context.settings) as http:
            report = await seed_demo_workspace(
                context.session_factory,
                workspace,
                context.settings,
                http=http,
                budget_guard=get_budget_guard(context.settings),
                now=now,
                run_playground=run_playground,
            )
    logger.info(
        "demo_seed_workspace_done",
        created=report.created,
        skipped=report.skipped,
        queue_items_added=report.queue_items_added,
        queue_items_completed=report.queue_items_completed,
        lab_calls=report.lab_calls,
        reconciliation_lines=report.reconciliation_lines,
        playground_runs=report.playground_runs,
        already_seeded=report.already_seeded,
    )


async def run_purge_demo_errors(context: TaskContext, payload: dict[str, Any]) -> None:
    from app.services.demo import ensure_demo_workspace  # noqa: PLC0415
    from app.services.demo_workspace_seed import purge_demo_errors  # noqa: PLC0415

    since = _parse_optional_iso(payload, "since")
    before = _parse_optional_iso(payload, "before")
    async with asyncio.timeout(SEED_WORKSPACE_TIMEOUT_S):
        async with context.session_factory() as db:
            workspace = await ensure_demo_workspace(db)
            report = await purge_demo_errors(db, workspace, since=since, before=before)
            await db.commit()
    logger.info(
        "demo_purge_errors_done",
        traces_deleted=report.traces_deleted,
        spans_deleted=report.spans_deleted,
        rollup_rows_rebuilt=report.rollup_rows_rebuilt,
    )
