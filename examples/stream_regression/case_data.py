"""Read closed, content-free v1 cases and supply deterministic neutral text."""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_CASE_BYTES = 64 * 1024
MAX_EVENTS = 64
_FIELDS = {"version", "protocol", "status", "events", "termination"}
_TEXT_EVENTS = {"text_delta", "assistant_role_text_delta"}


@dataclass(frozen=True)
class StreamCase:
    events: tuple[str, ...]
    text_fragments: tuple[str, ...]

    @property
    def expected_text(self) -> str:
        return "".join(self.text_fragments)


def selected_case_file() -> Path:
    """An explicit environment value never falls back to the hand-authored demo."""
    configured = os.environ.get("SPANLIGHT_STREAM_CASE")
    return (
        Path(configured) if configured is not None else Path(__file__).with_name("interrupted.json")
    )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Ambiguous stream case")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("Invalid stream case number")


def _events(value: Any) -> list[str]:
    if not isinstance(value, dict) or value.keys() != _FIELDS:
        raise ValueError("Unsupported stream case fields")
    if type(value["version"]) is not int or value["version"] != 1:
        raise ValueError("Unsupported stream case version")
    if type(value["status"]) is not int or value["status"] != 200:
        raise ValueError("Unsupported stream case status")
    if value["protocol"] != "openai.chat.completions.sse":
        raise ValueError("Unsupported stream case protocol")
    if value["termination"] != "clean_http_end_before_finish_and_done":
        raise ValueError("Unsupported stream case termination")
    events = value["events"]
    if not isinstance(events, list) or not 1 <= len(events) <= MAX_EVENTS:
        raise ValueError("Stream case must contain 1 to 64 events")
    if any(not isinstance(event, str) for event in events):
        raise ValueError("Unsupported stream case event")
    if events[0] not in {"assistant_role", *_TEXT_EVENTS}:
        raise ValueError("Unsupported initial stream event")
    if any(event != "text_delta" for event in events[1:]):
        raise ValueError("Only the first event may carry an assistant role")
    if not any(event in _TEXT_EVENTS for event in events):
        raise ValueError("Stream case needs a text delta")
    return events


def read_case(case_file: Path) -> StreamCase:
    with case_file.open("rb") as source:
        raw = source.read(MAX_CASE_BYTES + 1)
    if len(raw) > MAX_CASE_BYTES:
        raise ValueError("Stream case exceeds 64 KiB")
    try:
        value = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
    except (ValueError, RecursionError):
        raise ValueError("Invalid stream case JSON") from None
    events = _events(value)
    count = sum(event in _TEXT_EVENTS for event in events)
    fragments = (
        ("Partial reply",) if count == 1 else ("Partial ", *("sample ",) * (count - 2), "reply")
    )
    return StreamCase(tuple(events), fragments)
