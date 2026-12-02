"""`spanlight demo ...`: administrative commands for the public demo workspace."""

import asyncio
from datetime import UTC, datetime
from typing import Annotated

import typer
from sqlalchemy.ext.asyncio import AsyncSession

from app.budgets.guard import get_budget_guard
from app.config import get_settings
from app.db.session import create_engine, create_session_factory
from app.gateway.http import build_http_client
from app.services.demo import ensure_demo_workspace
from app.services.demo_evals import (
    NeedMoreTraces,
    NoAnthropicCredentialError,
    SeedReport,
    seed_evals,
)
from app.services.demo_workspace_seed import (
    PurgeErrorsReport,
    WorkspaceSeedReport,
    purge_demo_errors,
    seed_demo_workspace,
)

demo_app = typer.Typer(help="The public demo workspace.", no_args_is_help=True)


async def _seed() -> SeedReport:
    engine = create_engine(get_settings().database_url, pool_size=1)
    try:
        async with create_session_factory(engine)() as db:
            return await _seed_in(db)
    finally:
        await engine.dispose()


async def _seed_in(db: AsyncSession) -> SeedReport:
    workspace = await ensure_demo_workspace(db)
    report = await seed_evals(db, workspace, datetime.now(UTC))
    await db.commit()
    return report


def _report_text(report: SeedReport) -> str:
    if report.already_seeded:
        return f"already_seeded: nothing changed ({report.items} dataset items)."
    lines = ["Seeded the demo evaluations."]
    lines += [f"  {name}: {object_id}" for name, object_id in report.created.items()]
    lines += [f"  run {name}: {run_id} (queued)" for name, run_id in report.runs.items()]
    lines.append(f"  dataset items: {report.items}")
    if report.waiting:
        lines.append("The v2 run waits for the v1 run to end; run this command again then.")
    return "\n".join(lines)


def _workspace_report_text(report: WorkspaceSeedReport) -> str:
    if report.already_seeded:
        return "already_seeded: nothing changed."
    lines = ["Seeded the demo workspace."]
    lines += [f"  created: {item}" for item in report.created]
    if report.queue_items_added or report.queue_items_completed:
        lines.append(
            f"  review queue: +{report.queue_items_added} items "
            f"({report.queue_items_completed} reviewed)"
        )
    if report.lab_calls:
        lines.append(f"  lab faulted calls: {report.lab_calls}")
    if report.reconciliation_lines:
        lines.append(f"  reconciliation CSV lines: {report.reconciliation_lines}")
    if report.playground_runs:
        lines.append(f"  playground runs: {report.playground_runs}")
    lines += [f"  skipped: {item}" for item in report.skipped]
    return "\n".join(lines)


@demo_app.command("seed-evals")
def seed_evals_command() -> None:
    """Seed the demo project with a prompt, a dataset, a judge and an experiment.

    Creates the prompt `support/answer` (version 1 is the demo bot's answer prompt, version 2 a
    tightened rewrite; `production` points at 2 and `staging` at 1), the dataset
    `support-questions` from the 50 newest recorded demo answers, the judge `relevance`, and the
    experiment `answer-v1-vs-v2`. An experiment runs one run at a time, so the first call queues
    the version 1 run and a second call, once that run has ended, queues the version 2 run. The
    worker executes the runs, which are real provider calls under the demo credential: each run
    is capped at $0.50.

    Needs 50 recorded demo answers with stored payloads and an Anthropic credential on the demo
    organization (set ANTHROPIC_API_KEY and let the worker's demo job run first). Safe to repeat:
    what exists is kept and nothing is queued again. Exits 1 with `need 50 traces, found N` when
    there are too few.
    """
    try:
        report = asyncio.run(_seed())
    except NoAnthropicCredentialError:
        typer.echo("Error: demo org has no Anthropic credential", err=True)
        raise typer.Exit(code=1) from None
    except NeedMoreTraces as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(_report_text(report))


@demo_app.command("seed-workspace")
def seed_workspace_command(
    skip_playground: Annotated[
        bool,
        typer.Option(
            "--skip-playground",
            help="Do not run the two live Playground comparison calls.",
        ),
    ] = False,
) -> None:
    """Seed alerts, budgets, review queue, promoted metadata keys, Gateway Lab, CSV
    reconciliation and Playground traces in the public demo workspace. Idempotent."""
    settings = get_settings()

    async def _run() -> WorkspaceSeedReport:
        engine = create_engine(settings.database_url, pool_size=2)
        try:
            session_factory = create_session_factory(engine)
            async with session_factory() as db:
                workspace = await ensure_demo_workspace(db)
                await db.commit()
            async with build_http_client(settings) as http:
                return await seed_demo_workspace(
                    session_factory,
                    workspace,
                    settings,
                    http=http,
                    budget_guard=get_budget_guard(settings),
                    now=datetime.now(UTC),
                    run_playground=not skip_playground,
                )
        finally:
            await engine.dispose()

    typer.echo(_workspace_report_text(asyncio.run(_run())))


def _parse_iso(value: str | None, param_hint: str) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise typer.BadParameter(
            f"{value!r} is not an ISO 8601 date", param_hint=param_hint
        ) from exc
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


@demo_app.command("purge-errors")
def purge_errors_command(
    since: Annotated[
        str | None,
        typer.Option(
            "--since",
            help="Only purge error traces started at or after this ISO 8601 time.",
        ),
    ] = None,
    before: Annotated[
        str | None,
        typer.Option("--before", help="Only purge error traces started before this ISO 8601 time."),
    ] = None,
) -> None:
    """Delete failed `demo` environment traces (e.g. from an expired API key) and rebuild rollups.

    Leaves Gateway Lab fault-injected calls untouched.
    """
    since_dt = _parse_iso(since, "--since")
    before_dt = _parse_iso(before, "--before")

    async def _run() -> PurgeErrorsReport:
        engine = create_engine(get_settings().database_url, pool_size=1)
        try:
            async with create_session_factory(engine)() as db:
                workspace = await ensure_demo_workspace(db)
                report = await purge_demo_errors(db, workspace, since=since_dt, before=before_dt)
                await db.commit()
                return report
        finally:
            await engine.dispose()

    report = asyncio.run(_run())
    typer.echo(
        f"Purged {report.traces_deleted} error traces ({report.spans_deleted} spans); "
        f"rebuilt {report.rollup_rows_rebuilt} rollup rows."
    )
