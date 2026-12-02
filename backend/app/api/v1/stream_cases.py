"""Download trusted stream structure without exporting trace content or running a provider."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response

from app.api.deps import Access, DbSession, require
from app.core.errors import ProblemError, not_found
from app.core.permissions import Permission
from app.core.security import mark_uncacheable
from app.gateway.stream_case_schema import StreamCaseOut, UnavailableReason
from app.gateway.stream_case_store import load_stream_case

router = APIRouter(prefix="/projects/{project_id}", tags=["exports"])
CaseExporter = Annotated[Access, Depends(require(Permission.EXPORT_CREATE))]


def _unavailable(reason: UnavailableReason) -> ProblemError:
    return ProblemError(
        409,
        "STREAM_CASE_UNAVAILABLE",
        "Stream evidence is unavailable for this span.",
        extensions={"reason": reason},
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.get(
    "/traces/{trace_id}/spans/{span_id}/stream-case",
    response_model=StreamCaseOut,
    summary="Download an interrupted-stream regression case",
    responses={
        404: {"description": "The project or span does not exist or is inaccessible."},
        409: {
            "description": "STREAM_CASE_UNAVAILABLE: reason is evidence_missing, "
            "evidence_invalid, or not_gateway_owned."
        },
    },
)
async def download_stream_case(
    project_id: uuid.UUID,
    trace_id: str,
    span_id: str,
    access: CaseExporter,
    db: DbSession,
    response: Response,
) -> StreamCaseOut:
    """Return only the closed v1 case envelope as `stream-case.json`.

    Uses the existing export permission: a session or write-scoped personal access token held
    by a member, admin or owner. API keys cannot download cases. No object store or provider
    is needed. Evidence expires with its span; repeat downloads do not modify it.
    """
    project = access.require_project()
    result = await load_stream_case(db, project.id, trace_id, span_id)
    if result is None:
        raise not_found()
    if isinstance(result, str):
        raise _unavailable(result)
    mark_uncacheable(response)
    response.headers["Content-Disposition"] = 'attachment; filename="stream-case.json"'
    return result
