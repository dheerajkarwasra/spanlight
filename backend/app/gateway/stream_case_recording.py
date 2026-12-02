"""Bound optional HTTP observations independently of the span recorder's backlog."""

import asyncio
from functools import partial
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.observability import GATEWAY_STREAM_CASE_DROPS
from app.gateway.context import GatewayContext, GatewayRequest, GatewayResult
from app.gateway.record_tasks import _Writers
from app.gateway.stream_case_receipt import StreamCaseReceipt
from app.gateway.stream_case_store import attach_stream_case

# Each observer can inspect up to 64 KiB. Waiting for a commit retains only frame labels.
MAX_CAPTURES = 64
MAX_ATTACHMENTS = 8
ATTACH_TIMEOUT_S = 2.0


def start_capture(
    writers: _Writers, context: GatewayContext, request: GatewayRequest, result: GatewayResult
) -> StreamCaseReceipt | None:
    key_id = context.key_id
    count = request.body.get("n", 1)
    media_type = result.headers.get("content-type", "").partition(";")[0].strip().lower()
    if (
        key_id is None
        or request.surface != "chat_completions"
        or type(count) is not int
        or count != 1
        or result.status != 200
        or result.fault is not None
        or media_type != "text/event-stream"
    ):
        return None
    if len(writers.captures) >= MAX_CAPTURES:
        GATEWAY_STREAM_CASE_DROPS.labels("capture_capacity").inc()
        return None
    publish = partial(
        _enqueue,
        writers,
        context.write_sessions,
        context.project_id,
        key_id,
        result.trace_id,
        result.span_id,
    )
    receipt = StreamCaseReceipt(publish)
    writers.captures.add(receipt)
    return receipt


def _enqueue(
    writers: _Writers,
    sessions: async_sessionmaker[AsyncSession],
    project_id: UUID,
    key_id: UUID,
    trace_id: str,
    span_id: str,
    case: dict[str, object],
) -> None:
    if len(writers.attachments) >= MAX_ATTACHMENTS or writers.slots.locked():
        GATEWAY_STREAM_CASE_DROPS.labels("write_capacity").inc()
        return

    async def attach() -> None:
        try:
            async with asyncio.timeout(ATTACH_TIMEOUT_S), writers.attachment_slot, writers.slots:
                stored = await attach_stream_case(
                    sessions, project_id, key_id, trace_id, span_id, case
                )
            if not stored:
                GATEWAY_STREAM_CASE_DROPS.labels("row_unavailable").inc()
        except Exception:  # noqa: BLE001 - optional evidence must not fail the span or log its payloads
            GATEWAY_STREAM_CASE_DROPS.labels("write_error").inc()

    def release(task: asyncio.Task[None]) -> None:
        writers.attachments.discard(task)
        if task.cancelled():
            GATEWAY_STREAM_CASE_DROPS.labels("cancelled").inc()

    task = writers.loop.create_task(attach())
    writers.attachments.add(task)
    task.add_done_callback(release)
