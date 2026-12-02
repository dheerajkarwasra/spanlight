"""Content-free structural eligibility for an interrupted Chat Completions SSE stream.

This observes egress copies; it does not attest to HTTP status, send success or provenance.
The HTTP integration must establish those independently before exporting this structure.
Parsing is linear in observed bytes, bounded to 64 KiB and 64 supported events per stream.
Unlike the forgiving telemetry parser, uncertainty permanently makes this case ineligible.
"""

import json
from typing import Any

MAX_BODY_BYTES = 64 * 1024
MAX_EVENTS = 64
_REQUIRED_FIELDS = frozenset({"id", "object", "created", "model", "choices"})
_OPTIONAL_FIELDS = frozenset({"system_fingerprint", "service_tier", "usage"})


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Ambiguous JSON object")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("Non-finite JSON number")


def _is_text(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def _chunk(data: bytearray) -> dict[str, Any] | None:
    try:
        value = json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant
        )
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict) or not value.keys() >= _REQUIRED_FIELDS:
        return None
    if value.keys() - _REQUIRED_FIELDS - _OPTIONAL_FIELDS:
        return None
    if value["object"] != "chat.completion.chunk" or value.get("usage") is not None:
        return None
    if any(not _is_text(value[key]) or not value[key] for key in ("id", "model")):
        return None
    if type(value["created"]) is not int or value["created"] < 0:
        return None
    if any(
        value.get(key) is not None and not _is_text(value[key])
        for key in ("system_fingerprint", "service_tier")
    ):
        return None
    return value


def _delta(chunk: dict[str, Any]) -> dict[str, Any] | None:
    choices = chunk["choices"]
    if not isinstance(choices, list) or len(choices) != 1:
        return None
    choice = choices[0]
    if not isinstance(choice, dict) or not {"index", "delta", "finish_reason"} <= choice.keys():
        return None
    if choice.keys() - {"index", "delta", "finish_reason", "logprobs"}:
        return None
    if type(choice["index"]) is not int or choice["index"] != 0:
        return None
    if choice["finish_reason"] is not None or choice.get("logprobs") is not None:
        return None
    delta = choice["delta"]
    if not isinstance(delta, dict) or not delta or delta.keys() - {"role", "content", "refusal"}:
        return None
    if delta.get("refusal") is not None:
        return None
    if "role" in delta and delta["role"] != "assistant":
        return None
    if "content" in delta and not _is_text(delta["content"]):
        return None
    return delta


class StreamCaseCapture:
    """One bounded stream; failed or finalized captures never accept more observations."""

    def __init__(self) -> None:
        self._size = 0
        self._line = bytearray()
        self._data = bytearray()
        self._has_data = False
        self._event_seen = False
        self._after_cr = False
        self._failed = False
        self._finished = False
        self._overflowed = False
        self._events: list[str] = []
        self._has_text = False
        self._identity: tuple[str, str, int] | None = None

    @property
    def overflowed(self) -> bool:
        """Whether a byte or event cap made this capture ineligible."""
        return self._overflowed

    def feed(self, chunk: bytes) -> None:
        """Observe a copy without retaining content after its frame is classified."""
        if self._failed or not chunk:
            return
        if self._finished:
            self._fail()
            return
        if self._size + len(chunk) > MAX_BODY_BYTES:
            self._overflowed = True
            self._fail()
            return
        self._size += len(chunk)
        for byte in chunk:
            if self._after_cr:
                self._after_cr = False
                if byte == 10:
                    continue
            if byte in (10, 13):
                valid = self._read_line()
                self._line.clear()
                if not valid:
                    return
                self._after_cr = byte == 13
            else:
                self._line.append(byte)

    def _read_line(self) -> bool:
        try:
            self._line.decode("utf-8")
        except UnicodeError:
            self._fail()
            return False
        if not self._line:
            if self._has_data:
                self._read_event()
            elif self._event_seen:
                self._fail()
            self._data.clear()
            self._has_data = self._event_seen = False
        elif self._line.startswith(b":"):
            return True
        elif self._line.startswith(b"data:"):
            if self._has_data:
                self._data.append(10)
            self._data.extend(self._line[5:].removeprefix(b" "))
            self._has_data = True
        elif self._line == b"event: message" and not self._event_seen:
            self._event_seen = True
        else:
            self._fail()
        return not self._failed

    def _read_event(self) -> None:
        if len(self._events) >= MAX_EVENTS:
            self._overflowed = True
            self._fail()
            return
        chunk = _chunk(self._data)
        delta = _delta(chunk) if chunk is not None else None
        if delta is None or chunk is None:
            self._fail()
            return
        identity = (chunk["id"], chunk["model"], chunk["created"])
        if self._identity is not None and self._identity != identity:
            self._fail()
            return
        self._identity = identity
        has_role = "role" in delta
        has_text = bool(delta.get("content"))
        if (has_role and self._events) or not (has_role or has_text):
            self._fail()
            return
        if has_role:
            label = "assistant_role_text_delta" if has_text else "assistant_role"
        else:
            label = "text_delta"
        self._events.append(label)
        self._has_text |= has_text

    def _fail(self) -> None:
        self._failed = True
        self._line.clear()
        self._data.clear()
        self._identity = None
        self._events.clear()

    def finish(self) -> dict[str, object] | None:
        """Return structure, never an assertion that HTTP finished or the client received it."""
        self._finished = True
        if self._failed or self._line or self._has_data or self._event_seen or not self._has_text:
            self._fail()
            return None
        self._identity = None
        return {
            "version": 1,
            "protocol": "openai.chat.completions.sse",
            "status": 200,
            "events": list(self._events),
            "termination": "clean_http_end_before_finish_and_done",
        }
