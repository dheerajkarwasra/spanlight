"""Attach send evidence after recording, without replaying ingestion or accounting."""

import json
import uuid

from pydantic import ValidationError
from sqlalchemy import Text, case, cast, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Span
from app.db.rls import bind_project
from app.gateway.stream_case_schema import MAX_CASE_BYTES, StreamCaseOut, UnavailableReason
from app.ingest.reserved_attributes import CASE_ATTRIBUTE

_ATTACH = text(
    "UPDATE spans SET attributes = attributes || "
    "jsonb_build_object(CAST(:attribute AS text), CAST(:case AS jsonb)) "
    "WHERE project_id = :project_id AND source_key_id = :key_id "
    "AND trace_id = :trace_id AND span_id = :span_id "
    "AND (NOT (attributes ? :attribute) OR attributes -> :attribute = CAST(:case AS jsonb)) "
    "RETURNING span_id"
)


async def attach_stream_case(
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    key_id: uuid.UUID,
    trace_id: str,
    span_id: str,
    case: dict[str, object],
) -> bool:
    """Attach trusted, validated structure to its existing gateway span, once.

    An identical retry succeeds; a different case, missing row or different owner does not.
    Database errors propagate to the bounded caller. Nothing inserts a row, changes retention,
    or settles a budget here. Only the gateway's structural observer supplies `case`.
    """
    encoded = json.dumps(case, allow_nan=False)
    async with sessions() as db, db.begin():
        await bind_project(db, project_id)
        attached = await db.scalar(
            _ATTACH,
            {
                "project_id": project_id,
                "key_id": key_id,
                "trace_id": trace_id,
                "span_id": span_id,
                "attribute": CASE_ATTRIBUTE,
                "case": encoded,
            },
        )
    return attached is not None


async def load_stream_case(
    db: AsyncSession, project_id: uuid.UUID, trace_id: str, span_id: str
) -> StreamCaseOut | UnavailableReason | None:
    """Read bounded trusted evidence, an unavailable reason, or None for an absent span.

    The caller binds the transaction to the authorized project. Payloads, other attributes and
    invalid evidence are never returned. The v1 grammar needs less than the 4 KiB read bound.
    """
    evidence = Span.attributes[CASE_ATTRIBUTE]
    guarded = case(
        (
            Span.source_key_id.is_not(None)
            & (func.jsonb_typeof(evidence) == "object")
            & (func.octet_length(cast(evidence, Text)) <= MAX_CASE_BYTES),
            evidence,
        ),
        else_=None,
    )
    row = (
        await db.execute(
            select(Span.source_key_id, Span.attributes.has_key(CASE_ATTRIBUTE), guarded).where(
                Span.project_id == project_id,
                Span.trace_id == trace_id.lower(),
                Span.span_id == span_id.lower(),
            )
        )
    ).one_or_none()
    if row is None:
        return None
    source_key_id, has_evidence, candidate = row
    if source_key_id is None:
        return "not_gateway_owned"
    if not has_evidence:
        return "evidence_missing"
    try:
        return StreamCaseOut.model_validate(candidate)
    except ValidationError:
        # Validation errors contain input values; never log or return them.
        return "evidence_invalid"


__all__ = ["CASE_ATTRIBUTE", "attach_stream_case", "load_stream_case"]
