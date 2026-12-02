"""Serve a validated interrupted SSE case and its intact control over loopback HTTP."""

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from case_data import StreamCase, read_case


def _frames(case: StreamCase, *, intact: bool) -> list[bytes]:
    fragments = iter(case.text_fragments)
    choices = []
    for event in case.events:
        delta = {}
        if event in ("assistant_role", "assistant_role_text_delta"):
            delta["role"] = "assistant"
        if event in ("text_delta", "assistant_role_text_delta"):
            delta["content"] = next(fragments)
        choices.append({"index": 0, "delta": delta, "finish_reason": None})
    if intact:
        choices.append({"index": 0, "delta": {}, "finish_reason": "stop"})
    frames = []
    for choice in choices:
        chunk = {
            "id": "chatcmpl-local-fixture",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "local-fixture",
            "choices": [choice],
        }
        frames.append(b"data: " + json.dumps(chunk).encode("ascii") + b"\n\n")
    return [*frames, b"data: [DONE]\n\n"] if intact else frames


@contextmanager
def serve_stream(case_file: Path | StreamCase, *, intact: bool) -> Iterator[str]:
    """Serve exactly one request; expose invalid requests and hidden retries on context exit."""
    case = read_case(case_file) if isinstance(case_file, Path) else case_file
    frames = _frames(case, intact=intact)
    requests = 0
    completed = 0
    errors: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            self.request.settimeout(2)
            super().setup()

        def do_POST(self) -> None:
            nonlocal requests, completed
            requests += 1
            try:
                length = int(self.headers.get("Content-Length", "0"))
                assert 0 < length <= 65536 and not self.headers.get("Transfer-Encoding")
                body = json.loads(self.rfile.read(length))
                assert self.path == "/v1/chat/completions" and requests == 1
                assert isinstance(body, dict)
                assert body.get("stream") is True and body.get("n", 1) == 1
                assert isinstance(body.get("model"), str) and body["model"]
                messages = body["messages"]
                assert len(messages) == 1 and messages[0]["role"] == "user"
                assert isinstance(messages[0]["content"], str)
            except (AssertionError, KeyError, TypeError, ValueError, OSError):
                self.send_error(400, "Unexpected fixture request")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(sum(map(len, frames))))
            self.end_headers()
            try:
                for frame in frames:
                    self.wfile.write(frame)
                    self.wfile.flush()
                completed += 1
            except OSError:
                errors.append("Stream send failed")

        def log_error(self, format: str, *args: Any) -> None:
            errors.append("Unexpected or invalid fixture request")

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        assert not thread.is_alive(), "Loopback provider did not stop"
        assert not errors, "; ".join(errors)
        assert requests == completed == 1, "Expected exactly one complete model exchange"
