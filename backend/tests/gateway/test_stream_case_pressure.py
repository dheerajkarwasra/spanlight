"""Optional capture pressure cannot consume the ordinary recorder's capacity."""

import asyncio
import uuid
import weakref
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.observability import GATEWAY_STREAM_CASE_DROPS
from app.gateway import recorder
from app.gateway.context import GatewayContext, GatewayResult
from app.gateway.stream_case_recording import MAX_ATTACHMENTS, MAX_CAPTURES, start_capture
from app.ingest.reserved_attributes import CASE_ATTRIBUTE
from tests.gateway.support import CHAT_BODY, chat_frames, chat_request
from tests.gateway_fixtures import GatewayContextFactory, GatewayWorkspace
from tests.gateway_support import FakeProvider, metric_delta
from tests.helpers import span
from tests.ingest.support import telemetry_rows

CASE: dict[str, object] = {
    "version": 1,
    "protocol": "openai.chat.completions.sse",
    "status": 200,
    "events": ["assistant_role", "text_delta", "text_delta"],
    "termination": "clean_http_end_before_finish_and_done",
}


@pytest.fixture
def gateway_settings(gateway_settings: Settings) -> Settings:
    return gateway_settings.model_copy(update={"gateway_stream_case_capture_enabled": True})


@pytest.fixture(autouse=True)
async def own_writers(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    monkeypatch.setattr(recorder, "_writers", None)
    yield
    await recorder.drain(timeout_s=0)


def _result(value: dict[str, Any] | None = None) -> GatewayResult:
    return GatewayResult(
        status=200,
        headers={"content-type": "text/event-stream"},
        body=None,
        stream=None,
        trace_id=uuid.uuid4().hex if value is None else value["trace_id"],
        span_id=uuid.uuid4().hex[:16] if value is None else value["span_id"],
    )


async def _store(context: GatewayContext) -> dict[str, Any]:
    value = span(trace_id=uuid.uuid4().hex)
    recorder.record_soon(context, value)
    writers = recorder._writers_for(context)
    await asyncio.wait_for(asyncio.gather(*tuple(writers.pending)), 3)
    await asyncio.sleep(0)  # let the recorder's completion callbacks release their receipts
    return value


async def test_capture_limit_drops_observation_without_dropping_ordinary_storage(
    gateway_context: GatewayContextFactory,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    context = await gateway_context(keyed=True)
    writers = recorder._writers_for(context)
    request = chat_request()
    dropped = metric_delta(GATEWAY_STREAM_CASE_DROPS, reason="capture_capacity")
    receipts = [start_capture(writers, context, request, _result()) for _ in range(MAX_CAPTURES)]
    references = [weakref.ref(receipt) for receipt in receipts if receipt is not None]

    assert len(writers.captures) == 64
    assert start_capture(writers, context, request, _result()) is None
    assert dropped.value == 1
    saved = await _store(context)
    [row], _ = await telemetry_rows(session_factory, str(context.project_id))
    assert row["span_id"] == saved["span_id"]
    assert CASE_ATTRIBUTE not in row["attributes"]

    receipts.clear()
    assert all(reference() is None for reference in references)
    assert not writers.captures
    assert start_capture(writers, context, request, _result()) is not None


async def test_attachment_backlog_is_bounded_and_leaves_storage_slots_available(
    gateway_context: GatewayContextFactory,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    context = await gateway_context(keyed=True)
    writers = recorder._writers_for(context)
    values = [await _store(context) for _ in range(MAX_ATTACHMENTS + 1)]
    dropped = metric_delta(GATEWAY_STREAM_CASE_DROPS, reason="write_capacity")
    await writers.attachment_slot.acquire()
    try:
        for value in values:
            receipt = start_capture(writers, context, chat_request(), _result(value))
            assert receipt is not None
            receipt.stored(True)
            receipt.sent(CASE)
        del receipt
        assert len(writers.attachments) == 8
        assert dropped.value == 1

        ordinary = await _store(context)
        rows, _ = await telemetry_rows(session_factory, str(context.project_id))
        assert len(rows) == 10
        assert ordinary["span_id"] in {row["span_id"] for row in rows}
        assert all(CASE_ATTRIBUTE not in row["attributes"] for row in rows)
        assert not writers.captures
    finally:
        writers.attachment_slot.release()
        await recorder.drain(timeout_s=3)

    rows, _ = await telemetry_rows(session_factory, str(context.project_id))
    assert sum(CASE_ATTRIBUTE in row["attributes"] for row in rows) == 8
    assert not writers.attachments
    assert not recorder.pending_tasks()


async def test_busy_recorder_drops_case_and_still_writes_ordinary_span_after_release(
    gateway_context: GatewayContextFactory,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    context = await gateway_context(keyed=True)
    writers = recorder._writers_for(context)
    receipt = start_capture(writers, context, chat_request(), _result())
    assert receipt is not None
    dropped = metric_delta(GATEWAY_STREAM_CASE_DROPS, reason="write_capacity")
    for _ in range(context.settings.gateway_record_concurrency):
        await writers.slots.acquire()
    ordinary = span(trace_id=uuid.uuid4().hex)
    try:
        receipt.stored(True)
        receipt.sent(CASE)
        recorder.record_soon(context, ordinary)
        await asyncio.sleep(0)
        assert dropped.value == 1
        assert not writers.attachments
        assert len(writers.pending) == 1
        rows, _ = await telemetry_rows(session_factory, str(context.project_id))
        assert rows == []
    finally:
        for _ in range(context.settings.gateway_record_concurrency):
            writers.slots.release()
        await recorder.drain(timeout_s=3)

    [stored], _ = await telemetry_rows(session_factory, str(context.project_id))
    assert stored["span_id"] == ordinary["span_id"]
    assert CASE_ATTRIBUTE not in stored["attributes"]
    del receipt
    assert not writers.captures


async def test_drain_cancels_queued_attachment_and_storage_remains_usable(
    gateway_context: GatewayContextFactory,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    context = await gateway_context(keyed=True)
    writers = recorder._writers_for(context)
    original = await _store(context)
    cancelled = metric_delta(GATEWAY_STREAM_CASE_DROPS, reason="cancelled")
    await writers.attachment_slot.acquire()
    try:
        receipt = start_capture(writers, context, chat_request(), _result(original))
        assert receipt is not None
        reference = weakref.ref(receipt)
        receipt.stored(True)
        receipt.sent(CASE)
        del receipt
        await asyncio.sleep(0)  # attachment waits at the explicitly occupied slot
        assert len(writers.attachments) == 1

        await recorder.drain(timeout_s=0)

        assert cancelled.value == 1
        assert not writers.attachments
        assert not recorder.pending_tasks()
        assert reference() is None
        assert not writers.captures
        ordinary = await _store(context)
    finally:
        writers.attachment_slot.release()

    rows, _ = await telemetry_rows(session_factory, str(context.project_id))
    assert {row["span_id"] for row in rows} == {original["span_id"], ordinary["span_id"]}
    assert all(CASE_ATTRIBUTE not in row["attributes"] for row in rows)


@pytest.mark.parametrize("eligible", [False, True])
async def test_completed_http_response_releases_receipt_including_ineligible_capture(
    eligible: bool,
    gateway_context: GatewayContextFactory,
    gateway_workspace: GatewayWorkspace,
    fake_provider: FakeProvider,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    context = await gateway_context(keyed=True)
    writers = recorder._writers_for(context)
    frames = chat_frames()[:3] if eligible else chat_frames()
    fake_provider.reply_stream(frames)

    response = await gateway_workspace.gw.post(
        "/gw/v1/chat/completions", json={**CHAT_BODY, "stream": True}
    )
    await recorder.drain(timeout_s=3)

    assert response.status_code == 200
    [stored], _ = await telemetry_rows(session_factory, str(context.project_id))
    assert (CASE_ATTRIBUTE in stored["attributes"]) is eligible
    assert not writers.pending
    assert not writers.attachments
    assert not writers.captures
