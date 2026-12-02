"""Portable stream cases come only from eligible, opted-in gateway exchanges."""

import asyncio
import json
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import ClientDisconnect

from app.config import Settings
from app.core.observability import GATEWAY_RECORD_FAILURES, GATEWAY_STREAM_CASE_DROPS
from app.gateway import recorder, span_write
from app.ingest.pipeline import ingest_spans
from tests.asgi_harness import ClientGone, Message, call_asgi, is_last_body
from tests.gateway.support import CHAT_BODY, chat_frames
from tests.gateway_fixtures import GatewayWorkspace
from tests.gateway_support import (
    FakeProvider,
    drain_recorder,
    metric_delta,
    read_gateway_span,
    read_gateway_spans,
)
from tests.helpers import bearer
from tests.integration.network_support import serve_http

CASE_ATTRIBUTE = "spanlight.gateway.stream_case"
EXPECTED_CASE = {
    "version": 1,
    "protocol": "openai.chat.completions.sse",
    "status": 200,
    "events": ["assistant_role", "text_delta", "text_delta"],
    "termination": "clean_http_end_before_finish_and_done",
}


def _text_frames() -> list[bytes]:
    deltas = [{"role": "assistant"}, {"content": "Private "}, {"content": "reply"}]
    return [
        (
            "data: "
            + json.dumps(
                {
                    "id": "chatcmpl-private-id",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": "gpt-4.1-mini",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                }
            )
            + "\n\n"
        ).encode()
        for delta in deltas
    ]


def _stop_frame() -> bytes:
    terminal = json.loads(_text_frames()[0].decode().removeprefix("data: "))
    terminal["choices"] = [{"index": 0, "delta": {}, "finish_reason": "stop"}]
    return f"data: {json.dumps(terminal)}\n\n".encode()


@pytest.fixture
def gateway_settings(gateway_settings: Settings, request: pytest.FixtureRequest) -> Settings:
    parameter = getattr(request, "param", True)
    overrides = parameter if isinstance(parameter, dict) else {}
    return gateway_settings.model_copy(
        update={"gateway_stream_case_capture_enabled": parameter is not False, **overrides}
    )


async def _public_span(
    workspace: GatewayWorkspace, sessions: async_sessionmaker[AsyncSession]
) -> dict[str, Any]:
    stored = await read_gateway_span(sessions, workspace.project_id)
    response = await workspace.owner.get(
        f"/api/v1/projects/{workspace.project_id}/traces/"
        f"{stored['trace_id']}/spans/{stored['span_id']}"
    )
    assert response.status_code == 200, response.text
    detail = response.json()
    assert isinstance(detail, dict)
    return detail


async def _call(
    workspace: GatewayWorkspace, *, client: httpx.AsyncClient | None = None
) -> tuple[int, bytes]:
    async with (client or workspace.gw).stream(
        "POST", "/gw/v1/chat/completions", json={**CHAT_BODY, "stream": True}
    ) as response:
        received = b"".join([chunk async for chunk in response.aiter_raw()])
    return response.status_code, received


async def test_clean_eof_case_is_readable_without_capturing_prompt_or_output(
    gateway_workspace: GatewayWorkspace,
    fake_provider: FakeProvider,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    patched = await gateway_workspace.owner.patch(
        f"/api/v1/projects/{gateway_workspace.project_id}", json={"capture_payloads": False}
    )
    assert patched.status_code == 200, patched.text
    frames = _text_frames()
    fake_provider.reply_stream(frames)

    status, received = await _call(gateway_workspace)

    assert (status, received) == (200, b"".join(frames))
    saved = await _public_span(gateway_workspace, session_factory)
    assert saved["input"] is None
    assert saved["output"] is None
    assert saved["attributes"].get(CASE_ATTRIBUTE) == EXPECTED_CASE


async def test_clean_eof_case_is_captured_after_a_real_loopback_http_exchange(
    gateway_app: Any,
    gateway_workspace: GatewayWorkspace,
    fake_provider: FakeProvider,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    frames = _text_frames()
    fake_provider.reply_stream(frames)

    async with (
        serve_http(gateway_app) as base_url,
        httpx.AsyncClient(
            base_url=base_url,
            headers=bearer(gateway_workspace.gateway_key),
            trust_env=False,
        ) as client,
    ):
        status, received = await _call(gateway_workspace, client=client)

    assert (status, received) == (200, b"".join(frames))
    saved = await _public_span(gateway_workspace, session_factory)
    assert saved["attributes"].get(CASE_ATTRIBUTE) == EXPECTED_CASE
    assert saved["output"] == {"role": "assistant", "content": "Private reply"}


async def test_attachment_database_failure_keeps_the_response_and_ordinary_span(
    gateway_workspace: GatewayWorkspace,
    fake_provider: FakeProvider,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    frames = _text_frames()
    fake_provider.reply_stream(frames)
    drops = metric_delta(GATEWAY_STREAM_CASE_DROPS, reason="write_error")
    async with session_factory() as db, db.begin():
        await db.execute(
            text(
                "CREATE FUNCTION reject_test_stream_case() RETURNS trigger LANGUAGE plpgsql "
                "AS $$ BEGIN IF NEW.attributes ? 'spanlight.gateway.stream_case' THEN "
                "RAISE EXCEPTION 'test capture attachment refusal'; END IF; RETURN NEW; END $$"
            )
        )
        await db.execute(
            text(
                "CREATE TRIGGER reject_test_stream_case BEFORE UPDATE OF attributes ON spans "
                "FOR EACH ROW EXECUTE FUNCTION reject_test_stream_case()"
            )
        )
    try:
        status, received = await _call(gateway_workspace)
        saved = await _public_span(gateway_workspace, session_factory)
    finally:
        await drain_recorder()
        async with session_factory() as db, db.begin():
            await db.execute(text("DROP TRIGGER reject_test_stream_case ON spans"))
            await db.execute(text("DROP FUNCTION reject_test_stream_case()"))

    assert (status, received) == (200, b"".join(frames))
    assert saved["output"] == {"role": "assistant", "content": "Private reply"}
    assert CASE_ATTRIBUTE not in saved["attributes"]
    assert drops.value == 1


@pytest.mark.parametrize(
    "gateway_settings",
    [{"gateway_record_backlog": 1, "gateway_record_concurrency": 1}],
    indirect=True,
)
async def test_recorder_backlog_refusal_preserves_both_http_responses_and_no_phantom_case(
    gateway_workspace: GatewayWorkspace,
    fake_provider: FakeProvider,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(recorder, "_writers", None)
    frames = _text_frames()
    fake_provider.reply_stream(frames)
    fake_provider.reply_stream(frames)
    entered, release = asyncio.Event(), asyncio.Event()

    async def held_ingest(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        await release.wait()
        return await ingest_spans(*args, **kwargs)

    monkeypatch.setattr(span_write, "ingest_spans", held_ingest)
    refused = metric_delta(GATEWAY_RECORD_FAILURES, reason="overflow")
    try:
        first = await _call(gateway_workspace)
        await asyncio.wait_for(entered.wait(), 5)
        second = await _call(gateway_workspace)
    finally:
        release.set()
        await drain_recorder()

    assert first == second == (200, b"".join(frames))
    stored = await read_gateway_spans(session_factory, gateway_workspace.project_id)
    assert len(stored) == 1
    assert stored[0]["attributes"].get(CASE_ATTRIBUTE) == EXPECTED_CASE
    assert refused.value == 1


@pytest.mark.parametrize("gateway_settings", [False], indirect=True)
async def test_disabled_capture_forwards_the_same_cut_stream_without_a_case(
    gateway_workspace: GatewayWorkspace,
    fake_provider: FakeProvider,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    frames = _text_frames()
    fake_provider.reply_stream(frames)

    status, received = await _call(gateway_workspace)

    assert (status, received) == (200, b"".join(frames))
    saved = await _public_span(gateway_workspace, session_factory)
    assert CASE_ATTRIBUTE not in saved["attributes"]


@pytest.mark.parametrize("case", ["healthy", "role_only", "finish_without_done", "tool_call"])
async def test_ineligible_stream_has_no_portable_case(
    case: str,
    gateway_workspace: GatewayWorkspace,
    fake_provider: FakeProvider,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    frames = [*_text_frames(), _stop_frame(), b"data: [DONE]\n\n"]
    if case == "role_only":
        frames = frames[:1]
    elif case == "finish_without_done":
        frames = frames[:-1]
    elif case == "tool_call":
        tool = {
            "id": "chatcmpl-private-id",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "gpt-4.1-mini",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "content": "tool output",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call-local",
                                "type": "function",
                                "function": {"name": "refund", "arguments": "{}"},
                            }
                        ],
                    },
                    "finish_reason": None,
                }
            ],
        }
        frames = [*_text_frames(), f"data: {json.dumps(tool)}\n\n".encode()]
    fake_provider.reply_stream(frames)

    status, received = await _call(gateway_workspace)

    assert (status, received) == (200, b"".join(frames))
    saved = await _public_span(gateway_workspace, session_factory)
    assert CASE_ATTRIBUTE not in saved["attributes"]


async def test_lab_fault_is_not_attested_as_a_captured_provider_incident(
    gateway_workspace: GatewayWorkspace,
    fake_provider: FakeProvider,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    gateway = f"/api/v1/projects/{gateway_workspace.project_id}/gateway"
    created = await gateway_workspace.owner.post(
        f"{gateway}/fault-profiles",
        json={
            "name": "capture stream cut",
            "scenario": "truncated_stream",
            "params": {"after_chunks": 3},
        },
    )
    assert created.status_code == 201, created.text
    attached = await gateway_workspace.owner.patch(
        f"{gateway}/keys/{gateway_workspace.gateway_key_id}",
        json={"fault_profile_id": created.json()["id"]},
    )
    assert attached.status_code == 200, attached.text
    frames = [*_text_frames(), _stop_frame(), b"data: [DONE]\n\n"]
    fake_provider.reply_stream(frames)

    status, received = await _call(gateway_workspace)

    assert (status, received) == (200, b"".join(frames[:3]))
    saved = await _public_span(gateway_workspace, session_factory)
    assert CASE_ATTRIBUTE not in saved["attributes"]


async def test_capture_observes_egress_after_the_injected_usage_chunk_is_filtered(
    gateway_workspace: GatewayWorkspace,
    fake_provider: FakeProvider,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    frames = _text_frames()
    hidden_usage = chat_frames()[11]
    fake_provider.reply_stream([*frames, hidden_usage])

    status, received = await _call(gateway_workspace)

    assert (status, received) == (200, b"".join(frames))
    assert hidden_usage not in received
    saved = await _public_span(gateway_workspace, session_factory)
    assert saved["attributes"].get(CASE_ATTRIBUTE) == EXPECTED_CASE


async def test_a_usage_only_chunk_requested_by_the_client_makes_the_case_ineligible(
    gateway_workspace: GatewayWorkspace,
    fake_provider: FakeProvider,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    frames = [*_text_frames(), chat_frames()[11]]
    fake_provider.reply_stream(frames)

    async with gateway_workspace.gw.stream(
        "POST",
        "/gw/v1/chat/completions",
        json={**CHAT_BODY, "stream": True, "stream_options": {"include_usage": True}},
    ) as response:
        received = b"".join([chunk async for chunk in response.aiter_raw()])

    assert (response.status_code, received) == (200, b"".join(frames))
    saved = await _public_span(gateway_workspace, session_factory)
    assert CASE_ATTRIBUTE not in saved["attributes"]


@pytest.mark.parametrize("final_send", ["fails", "blocked_then_cancelled"])
async def test_committed_span_gets_no_case_when_the_final_http_send_does_not_succeed(
    final_send: str,
    gateway_app: Any,
    gateway_workspace: GatewayWorkspace,
    fake_provider: FakeProvider,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    frames = _text_frames()
    fake_provider.reply_stream(frames)
    reached_final_send = asyncio.Event()
    sent: list[bytes] = []
    committed: list[dict[str, Any]] = []

    async def transmit(message: Message) -> None:
        if message["type"] == "http.response.body" and message.get("body"):
            sent.append(message["body"])
        if is_last_body(message):
            committed.append(await read_gateway_span(session_factory, gateway_workspace.project_id))
            reached_final_send.set()
            if final_send == "fails":
                raise ClientGone("final response body send failed")
            await asyncio.Event().wait()

    call = asyncio.create_task(
        call_asgi(
            gateway_app,
            "/gw/v1/chat/completions",
            headers=[
                ("authorization", f"Bearer {gateway_workspace.gateway_key}"),
                ("content-type", "application/json"),
            ],
            body=json.dumps({**CHAT_BODY, "stream": True}).encode(),
            on_message=transmit,
            spec_version="2.4",
        )
    )
    try:
        if final_send == "fails":
            with pytest.raises(ClientDisconnect):
                await asyncio.wait_for(call, 5)
        else:
            await asyncio.wait_for(reached_final_send.wait(), 5)
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
    finally:
        if not call.done():
            call.cancel()
        await asyncio.gather(call, return_exceptions=True)

    assert b"".join(sent) == b"".join(frames)
    assert len(committed) == 1
    assert CASE_ATTRIBUTE not in committed[0]["attributes"]
    saved = await _public_span(gateway_workspace, session_factory)
    assert CASE_ATTRIBUTE not in saved["attributes"]
