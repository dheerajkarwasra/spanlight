"""The export accepts exactly the capture grammar, with no value coercion."""

from typing import Any

import pytest
from pydantic import ValidationError

from app.gateway.stream_case_schema import StreamCaseOut

CASE: dict[str, Any] = {
    "version": 1,
    "protocol": "openai.chat.completions.sse",
    "status": 200,
    "events": ["assistant_role", "text_delta"],
    "termination": "clean_http_end_before_finish_and_done",
}


@pytest.mark.parametrize(
    "events",
    [
        ["text_delta"],
        ["assistant_role", "text_delta"],
        ["assistant_role_text_delta"],
        ["assistant_role_text_delta", "text_delta"],
        ["assistant_role", *(["text_delta"] * 63)],
    ],
)
def test_supported_content_free_sequences_are_preserved(events: list[str]) -> None:
    value = {**CASE, "events": events}
    assert StreamCaseOut.model_validate(value).model_dump() == value


@pytest.mark.parametrize(
    "updates",
    [
        {"version": True},
        {"version": 1.0},
        {"version": "1"},
        {"version": 2},
        {"status": 200.0},
        {"status": "200"},
        {"status": True},
        {"status": 201},
        {"protocol": "python"},
        {"termination": "transport_reset"},
        {"events": []},
        {"events": ["assistant_role"]},
        {"events": ["text_delta", "assistant_role"]},
        {"events": ["assistant_role", "assistant_role_text_delta"]},
        {"events": ["text_delta", "assistant_role_text_delta"]},
        {"events": ["tool_call"]},
        {"events": ["text_delta"] * 65},
        {"events": "text_delta"},
        {"events": ("text_delta",)},
        {"events": [True]},
        {"prompt": "private"},
        {"source_span_id": "private"},
    ],
)
def test_untrusted_or_unsupported_case_shapes_are_refused(updates: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        StreamCaseOut.model_validate({**CASE, **updates})


@pytest.mark.parametrize("missing", ["version", "protocol", "status", "events", "termination"])
def test_all_five_envelope_fields_are_required(missing: str) -> None:
    value = dict(CASE)
    del value[missing]
    with pytest.raises(ValidationError):
        StreamCaseOut.model_validate(value)
