"""Structural case eligibility, fragmentation and privacy without network or database I/O."""

import json
from itertools import pairwise
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.gateway.stream_case import StreamCaseCapture


def frame(delta: dict[str, Any], **changes: Any) -> bytes:
    chunk = {
        "id": "private-provider-id",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "private-model",
        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
        **changes,
    }
    return b"data: " + json.dumps(chunk).encode() + b"\n\n"


PREFIX = frame({"role": "assistant"}) + frame({"content": "Customer secret 🔐"})
CASE = {
    "version": 1,
    "protocol": "openai.chat.completions.sse",
    "status": 200,
    "events": ["assistant_role", "text_delta"],
    "termination": "clean_http_end_before_finish_and_done",
}


def test_capture_exports_only_fixed_structure() -> None:
    capture = StreamCaseCapture()
    capture.feed(PREFIX)
    assert capture.finish() == CASE


@pytest.mark.parametrize("ending", [b"\n", b"\r", b"\r\n"])
def test_single_byte_fragments_preserve_sse_line_endings(ending: bytes) -> None:
    capture = StreamCaseCapture()
    for byte in PREFIX.replace(b"\n", ending):
        capture.feed(bytes([byte]))
    assert capture.finish() == CASE


def test_comments_and_multiline_data_keep_only_supported_event_shapes() -> None:
    body = frame({"content": "private"}).replace(
        b'data: {"id"', b'event: message\ndata: {\ndata: "id"'
    )
    capture = StreamCaseCapture()
    capture.feed(b": heartbeat\n\n" + body + b": heartbeat\n\n")
    assert capture.finish() == {**CASE, "events": ["text_delta"]}


@given(st.lists(st.integers(min_value=0, max_value=len(PREFIX)), max_size=30))
def test_arbitrary_fragmentation_preserves_the_case(cuts: list[int]) -> None:
    capture = StreamCaseCapture()
    positions = sorted([0, *cuts, len(PREFIX)])
    for start, end in pairwise(positions):
        capture.feed(PREFIX[start:end])
    assert capture.finish() == CASE


def test_combined_role_and_text_has_its_own_fixed_label() -> None:
    capture = StreamCaseCapture()
    capture.feed(frame({"role": "assistant", "content": "private"}))
    assert capture.finish() == {**CASE, "events": ["assistant_role_text_delta"]}


def test_explicit_null_refusal_is_equivalent_to_absent() -> None:
    capture = StreamCaseCapture()
    capture.feed(frame({"role": "assistant", "content": "", "refusal": None}))
    capture.feed(frame({"content": "private", "refusal": None}))
    assert capture.finish() == CASE


@pytest.mark.parametrize(
    "body",
    [
        PREFIX + b": malformed \xff\n\n",
        frame({"content": "\ud800"}),
        frame({"content": "x"}, id="\udfff"),
        frame({"content": "x"}, model="\ud800"),
        frame({"refusal": None}),
        b"data: " + b"[" * 1500 + b"0" + b"]" * 1500 + b"\n\n",
    ],
)
def test_malformed_unicode_and_ambiguous_content_are_ineligible(body: bytes) -> None:
    capture = StreamCaseCapture()
    capture.feed(body)
    assert capture.finish() is None


@pytest.mark.parametrize(
    "suffix",
    [
        b"data: [DONE]\n\n",
        b'data: {"error":{"message":"private"}}\n\n',
        frame({}, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}]),
        b"data: {broken}\n\n",
        b"data: \xff\n\n",
        b'data: {"choices":[],"choices":[]}\n\n',
        b'data: {"value":NaN}\n\n',
        b"event: error\ndata: {}\n\n",
        b"id: private\ndata: {}\n\n",
        frame({"tool_calls": []}),
        frame({"function_call": {"name": "private"}}),
        frame({"refusal": "private"}),
        frame({"reasoning_content": "private"}),
        frame({"content": None}),
        frame({"content": ""}),
        frame({"role": "assistant"}),
        frame({"role": "user", "content": "private"}),
        frame({"content": "private"}, choices=[]),
        frame({"content": "private"}, choices=[{}, {}]),
        frame({}, choices=[{"index": True, "delta": {"content": "x"}, "finish_reason": None}]),
        frame({"content": "private"}, usage={"completion_tokens": 3}),
        frame({"content": "private"}, id="different-response"),
        frame({"content": "private"}, model="different-model"),
        frame({"content": "private"}, surprise="private"),
        b"data: {}",
        b"data: {}\n",
    ],
)
def test_unsupported_or_unfinished_stream_never_exports(suffix: bytes) -> None:
    capture = StreamCaseCapture()
    capture.feed(PREFIX + suffix)
    assert capture.finish() is None


@pytest.mark.parametrize("body", [b"", b"\n", b": heartbeat\n\n", frame({"role": "assistant"})])
def test_no_text_means_no_case(body: bytes) -> None:
    capture = StreamCaseCapture()
    capture.feed(body)
    assert capture.finish() is None


def test_byte_limit_accepts_the_boundary_and_rejects_one_more_byte() -> None:
    overhead = len(frame({"content": ""}))
    body = frame({"content": "x" * (65536 - overhead)})
    capture = StreamCaseCapture()
    capture.feed(body)
    assert capture.finish() == {**CASE, "events": ["text_delta"]}
    assert capture.overflowed is False

    excessive = StreamCaseCapture()
    excessive.feed(body + b"\n")
    assert excessive.finish() is None
    assert excessive.overflowed is True


def test_maximum_body_can_arrive_one_byte_at_a_time() -> None:
    overhead = len(frame({"content": ""}))
    body = frame({"content": "x" * (65536 - overhead)})
    capture = StreamCaseCapture()
    for byte in body:
        capture.feed(bytes([byte]))
    assert capture.finish() == {**CASE, "events": ["text_delta"]}


def test_event_limit_accepts_sixty_four_and_rejects_sixty_five() -> None:
    capture = StreamCaseCapture()
    capture.feed(frame({"content": "x"}) * 64)
    assert capture.finish() == {**CASE, "events": ["text_delta"] * 64}
    assert capture.overflowed is False

    excessive = StreamCaseCapture()
    excessive.feed(frame({"content": "x"}) * 65)
    assert excessive.finish() is None
    assert excessive.overflowed is True


def test_malformed_and_finished_streams_do_not_report_a_capture_limit() -> None:
    capture = StreamCaseCapture()
    capture.feed(b"data: malformed\n\n")
    assert capture.finish() is None
    assert capture.overflowed is False

    finished = StreamCaseCapture()
    finished.feed(PREFIX)
    assert finished.finish() == CASE
    finished.feed(b"x" * 65537)
    assert finished.finish() is None
    assert finished.overflowed is False


def test_failed_capture_cannot_recover_with_later_valid_bytes() -> None:
    capture = StreamCaseCapture()
    capture.feed(b"data: not-json\n\n")
    capture.feed(PREFIX)
    assert capture.finish() is None


def test_finished_capture_is_stable_and_owns_its_returned_list() -> None:
    capture = StreamCaseCapture()
    capture.feed(PREFIX)
    result = capture.finish()
    assert result is not None
    events = result["events"]
    assert isinstance(events, list)
    events.append("tampered")
    assert capture.finish() == CASE


def test_feed_after_finish_invalidates_the_case() -> None:
    capture = StreamCaseCapture()
    capture.feed(PREFIX)
    assert capture.finish() == CASE
    capture.feed(b"data: [DONE]\n\n")
    assert capture.finish() is None
