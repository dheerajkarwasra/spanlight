"""Stream cases download as bounded data under the existing export permission."""

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Span, Trace
from app.db.rls import bind_project
from app.gateway.stream_case_store import CASE_ATTRIBUTE, attach_stream_case
from app.ingest.pipeline import IngestTarget, ingest_spans
from tests.gateway_fixtures import GatewayWorkspace
from tests.helpers import (
    Browser,
    bearer,
    create_api_key,
    create_token,
    create_workspace,
    join_with_role,
    span,
)
from tests.ingest.support import telemetry_rows

CASE: dict[str, Any] = {
    "version": 1,
    "protocol": "openai.chat.completions.sse",
    "status": 200,
    "events": ["assistant_role", "text_delta", "text_delta"],
    "termination": "clean_http_end_before_finish_and_done",
}


def _path(project: object, trace: str, item: str) -> str:
    return f"/api/v1/projects/{project}/traces/{trace}/spans/{item}/stream-case"


@pytest.fixture
async def recorded(
    gateway_workspace: GatewayWorkspace, session_factory: async_sessionmaker[AsyncSession]
) -> dict[str, Any]:
    value = span(
        trace_id=uuid.uuid4().hex,
        attributes={"private": "private-attribute-secret"},
        input={"private": "private-input-secret"},
        output={"private": "private-output-secret"},
    )
    target = IngestTarget(
        project_id=gateway_workspace.project_id,
        org_id=gateway_workspace.org_id,
        source_key_id=gateway_workspace.gateway_key_id,
        capture_payloads=True,
    )
    async with session_factory() as db, db.begin():
        outcome = await ingest_spans(db, target, [value])
    assert outcome.accepted == 1
    assert await attach_stream_case(
        session_factory,
        gateway_workspace.project_id,
        gateway_workspace.gateway_key_id,
        value["trace_id"],
        value["span_id"],
        CASE,
    )
    return value


async def test_session_repeat_downloads_are_fixed_content_free_data_and_do_not_change_storage(
    gateway_workspace: GatewayWorkspace,
    recorded: dict[str, Any],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    path = _path(gateway_workspace.project_id, recorded["trace_id"], recorded["span_id"])
    before = await telemetry_rows(session_factory, str(gateway_workspace.project_id))

    first = await gateway_workspace.owner.get(path)
    second = await gateway_workspace.owner.get(path)

    assert first.status_code == second.status_code == 200
    assert first.json() == CASE
    assert first.content == second.content
    assert first.headers["content-type"] == "application/json"
    assert first.headers["content-disposition"] == 'attachment; filename="stream-case.json"'
    assert first.headers["cache-control"] == "no-store"
    assert first.headers["pragma"] == "no-cache"
    assert b"private" not in first.content
    assert recorded["trace_id"].encode() not in first.content
    assert recorded["span_id"].encode() not in first.content
    assert await telemetry_rows(session_factory, str(gateway_workspace.project_id)) == before


@pytest.mark.parametrize(
    ("scope", "status", "code"), [("write", 200, None), ("read", 403, "TOKEN_SCOPE")]
)
async def test_personal_access_token_needs_existing_export_write_scope(
    scope: str,
    status: int,
    code: str | None,
    gateway_workspace: GatewayWorkspace,
    gateway_client: httpx.AsyncClient,
    recorded: dict[str, Any],
) -> None:
    token = await create_token(gateway_workspace.owner, scope=scope)
    response = await gateway_client.get(
        _path(gateway_workspace.project_id, recorded["trace_id"], recorded["span_id"]),
        headers=bearer(token["token"]),
    )
    assert response.status_code == status, response.text
    if code is None:
        assert response.json() == CASE
    else:
        assert response.json()["code"] == code


@pytest.mark.parametrize(("role", "status"), [("member", 200), ("viewer", 403)])
async def test_membership_must_hold_existing_export_permission(
    role: str,
    status: int,
    gateway_workspace: GatewayWorkspace,
    recorded: dict[str, Any],
    browser_factory: Any,
) -> None:
    actor: Browser = await browser_factory("export-reader@example.com")
    await join_with_role(gateway_workspace.owner, actor, str(gateway_workspace.org_id), role)
    response = await actor.get(
        _path(gateway_workspace.project_id, recorded["trace_id"], recorded["span_id"])
    )
    assert response.status_code == status, response.text
    if status == 403:
        assert response.json()["code"] == "FORBIDDEN"


async def test_api_key_and_unauthenticated_request_cannot_download(
    gateway_workspace: GatewayWorkspace,
    gateway_client: httpx.AsyncClient,
    recorded: dict[str, Any],
) -> None:
    key = await create_api_key(
        gateway_workspace.owner,
        str(gateway_workspace.project_id),
        scopes=["traces:read"],
    )
    path = _path(gateway_workspace.project_id, recorded["trace_id"], recorded["span_id"])
    anonymous = await gateway_client.get(path)
    api_key = await gateway_client.get(path, headers=bearer(key["secret"]))
    assert (anonymous.status_code, anonymous.json()["code"]) == (401, "UNAUTHORIZED")
    assert (api_key.status_code, api_key.json()["code"]) == (403, "KEY_SCOPE")


async def test_cross_tenant_and_wrong_project_ids_are_normal_not_found(
    gateway_workspace: GatewayWorkspace,
    recorded: dict[str, Any],
    browser_factory: Any,
) -> None:
    outsider: Browser = await browser_factory("other-export-owner@example.com")
    other = await create_workspace(outsider)
    foreign = await outsider.get(
        _path(gateway_workspace.project_id, recorded["trace_id"], recorded["span_id"])
    )
    wrong_project = await outsider.get(
        _path(other.project_id, recorded["trace_id"], recorded["span_id"])
    )
    missing_project = await gateway_workspace.owner.get(
        _path(uuid.uuid4(), recorded["trace_id"], recorded["span_id"])
    )
    for response in (foreign, wrong_project, missing_project):
        assert response.status_code == 404, response.text
        assert response.json()["code"] == "NOT_FOUND"
        assert "events" not in response.json()


@pytest.mark.parametrize("missing", ["trace", "span", "deleted"])
async def test_missing_or_deleted_span_is_not_found(
    missing: str,
    gateway_workspace: GatewayWorkspace,
    recorded: dict[str, Any],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    if missing == "deleted":
        async with session_factory() as db, db.begin():
            await bind_project(db, gateway_workspace.project_id)
            await db.execute(delete(Trace).where(Trace.trace_id == recorded["trace_id"]))
    response = await gateway_workspace.owner.get(
        _path(
            gateway_workspace.project_id,
            uuid.uuid4().hex if missing == "trace" else recorded["trace_id"],
            uuid.uuid4().hex[:16] if missing == "span" else recorded["span_id"],
        )
    )
    assert (response.status_code, response.json()["code"]) == (404, "NOT_FOUND")


@pytest.mark.parametrize(
    ("evidence", "owned", "reason"),
    [
        ({}, True, "evidence_missing"),
        ({CASE_ATTRIBUTE: CASE}, False, "not_gateway_owned"),
        ({CASE_ATTRIBUTE: {**CASE, "private": "private-corrupt-secret"}}, True, "evidence_invalid"),
        ({CASE_ATTRIBUTE: {**CASE, "version": True}}, True, "evidence_invalid"),
        ({CASE_ATTRIBUTE: {**CASE, "status": 200.0}}, True, "evidence_invalid"),
        ({CASE_ATTRIBUTE: "private-corrupt-secret"}, True, "evidence_invalid"),
        (
            {CASE_ATTRIBUTE: {**CASE, "events": ["private-corrupt-secret" * 1000]}},
            True,
            "evidence_invalid",
        ),
    ],
)
async def test_unavailable_evidence_returns_bounded_reason_without_echoing_data(
    evidence: dict[str, Any],
    owned: bool,
    reason: str,
    gateway_workspace: GatewayWorkspace,
    recorded: dict[str, Any],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as db, db.begin():
        await bind_project(db, gateway_workspace.project_id)
        await db.execute(
            update(Span)
            .where(Span.trace_id == recorded["trace_id"], Span.span_id == recorded["span_id"])
            .values(
                attributes=evidence,
                source_key_id=gateway_workspace.gateway_key_id if owned else None,
            )
        )
    response = await gateway_workspace.owner.get(
        _path(gateway_workspace.project_id, recorded["trace_id"], recorded["span_id"])
    )
    assert response.status_code == 409, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "STREAM_CASE_UNAVAILABLE"
    assert response.json()["reason"] == reason
    assert "private" not in response.text
