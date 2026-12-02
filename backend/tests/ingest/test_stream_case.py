"""Only server-owned spans can hold immutable interrupted-stream evidence."""

import uuid
from time import time_ns
from typing import Any

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Span
from app.db.rls import bind_project
from app.gateway.stream_case_store import attach_stream_case
from app.ingest.pipeline import IngestTarget, ingest_spans
from tests.helpers import Workspace, bearer, span
from tests.ingest.support import (
    ingest_native,
    otlp_json_document,
    otlp_json_span,
    telemetry_rows,
)

CASE_ATTRIBUTE = "spanlight.gateway.stream_case"
CASE: dict[str, object] = {
    "version": 1,
    "protocol": "openai.chat.completions.sse",
    "status": 200,
    "events": ["assistant_role", "text_delta"],
    "termination": "clean_http_end_before_finish_and_done",
}


@pytest.mark.parametrize("protocol", ["native", "otlp-json", "otlp-protobuf"])
async def test_untrusted_ingest_drops_only_reserved_case_attribute(
    protocol: str,
    client: httpx.AsyncClient,
    workspace: Workspace,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    attributes = {CASE_ATTRIBUTE: "forged", f"{CASE_ATTRIBUTE}.note": "keep", "note": "keep"}
    if protocol == "native":
        response = await ingest_native(
            client, workspace, [span(trace_id=uuid.uuid4().hex, attributes=attributes)]
        )
    elif protocol == "otlp-json":
        response = await client.post(
            "/v1/otlp/traces",
            headers=bearer(workspace.api_key),
            json=otlp_json_document(otlp_json_span(attributes)),
        )
    else:
        request = ExportTraceServiceRequest()
        item = request.resource_spans.add().scope_spans.add().spans.add()
        item.trace_id, item.span_id = uuid.uuid4().bytes, uuid.uuid4().bytes[:8]
        item.name = "stream"
        item.end_time_unix_nano = time_ns()
        item.start_time_unix_nano = item.end_time_unix_nano - 1_000_000
        item.attributes.extend(
            KeyValue(key=key, value=AnyValue(string_value=value))
            for key, value in attributes.items()
        )
        response = await client.post(
            "/v1/otlp/traces",
            headers={**bearer(workspace.api_key), "Content-Type": "application/x-protobuf"},
            content=request.SerializeToString(),
        )

    assert response.status_code == 200, response.text
    [stored], _ = await telemetry_rows(session_factory, workspace.project_id)
    assert CASE_ATTRIBUTE not in stored["attributes"]
    assert stored["attributes"]["note"] == "keep"
    assert stored["attributes"][f"{CASE_ATTRIBUTE}.note"] == "keep"


async def _seed(
    sessions: async_sessionmaker[AsyncSession], workspace: Workspace, key_id: uuid.UUID | None
) -> dict[str, Any]:
    value = span(trace_id=uuid.uuid4().hex, attributes={"note": "original"})
    target = IngestTarget(
        project_id=uuid.UUID(workspace.project_id),
        org_id=uuid.UUID(workspace.org_id),
        capture_payloads=False,
        source_key_id=key_id,
    )
    async with sessions() as db, db.begin():
        outcome = await ingest_spans(db, target, [value])
    assert outcome.accepted == 1
    return value


async def test_attach_is_immutable_idempotent_and_changes_no_other_span_fields(
    workspace: Workspace, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    key_id = uuid.uuid4()
    value = await _seed(session_factory, workspace, key_id)
    [before], traces_before = await telemetry_rows(session_factory, workspace.project_id)
    args = (
        session_factory,
        uuid.UUID(workspace.project_id),
        key_id,
        value["trace_id"],
        value["span_id"],
    )

    assert await attach_stream_case(*args, CASE) is True
    assert await attach_stream_case(*args, CASE) is True
    assert await attach_stream_case(*args, {**CASE, "events": ["text_delta"]}) is False

    [after], traces_after = await telemetry_rows(session_factory, workspace.project_id)
    assert after == {**before, "attributes": {"note": "original", CASE_ATTRIBUTE: CASE}}
    assert traces_after == traces_before


@pytest.mark.parametrize("mismatch", ["project", "key", "trace", "span", "native", "deleted"])
async def test_attach_never_inserts_or_attaches_to_another_owner(
    mismatch: str,
    workspace: Workspace,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    key_id = uuid.uuid4()
    project_id = uuid.UUID(workspace.project_id)
    value = await _seed(session_factory, workspace, None if mismatch == "native" else key_id)
    if mismatch == "deleted":
        async with session_factory() as db, db.begin():
            await bind_project(db, project_id)
            await db.execute(delete(Span).where(Span.project_id == project_id))
    before = await telemetry_rows(session_factory, workspace.project_id)

    attached = await attach_stream_case(
        session_factory,
        uuid.uuid4() if mismatch == "project" else project_id,
        uuid.uuid4() if mismatch == "key" else key_id,
        "a" * 32 if mismatch == "trace" else value["trace_id"],
        "b" * 16 if mismatch == "span" else value["span_id"],
        CASE,
    )

    assert attached is False
    assert await telemetry_rows(session_factory, workspace.project_id) == before


@pytest.mark.parametrize("same_key", [True, False])
async def test_gateway_reupsert_preserves_case_only_for_same_source_key(
    same_key: bool,
    workspace: Workspace,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    key_id = uuid.uuid4()
    project_id = uuid.UUID(workspace.project_id)
    value = await _seed(session_factory, workspace, key_id)
    assert await attach_stream_case(
        session_factory, project_id, key_id, value["trace_id"], value["span_id"], CASE
    )
    target = IngestTarget(
        project_id=project_id,
        org_id=uuid.UUID(workspace.org_id),
        capture_payloads=False,
        source_key_id=key_id if same_key else uuid.uuid4(),
    )
    replacement = {**value, "attributes": {"note": "replacement", CASE_ATTRIBUTE: "forged"}}

    async with session_factory() as db, db.begin():
        outcome = await ingest_spans(db, target, [replacement])

    assert outcome.accepted == 1
    [stored], _ = await telemetry_rows(session_factory, workspace.project_id)
    assert stored["attributes"] == (
        {"note": "replacement", CASE_ATTRIBUTE: CASE} if same_key else {"note": "replacement"}
    )
