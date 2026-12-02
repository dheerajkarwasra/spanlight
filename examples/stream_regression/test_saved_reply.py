"""Exercise the complete reply handler against a real loopback model endpoint."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from case_data import read_case, selected_case_file
from openai import DefaultHttpxClient, OpenAI
from stream_provider import serve_stream
from support_app import SupportApp


@contextmanager
def support_app(tmp_path: Path, *, intact: bool) -> Iterator[tuple[SupportApp, str]]:
    case = read_case(selected_case_file())
    with (
        serve_stream(case, intact=intact) as base_url,
        OpenAI(
            base_url=base_url,
            api_key="loopback-test-only",
            max_retries=0,
            timeout=5.0,
            http_client=DefaultHttpxClient(trust_env=False),
        ) as client,
    ):
        yield SupportApp(client, tmp_path / "replies.sqlite3"), case.expected_text


def test_interrupted_reply_stays_incomplete(tmp_path: Path) -> None:
    with support_app(tmp_path, intact=False) as (app, expected_text):
        reply_id = app.ask("Explain the return policy")
        reply = app.read_saved_reply(reply_id)

    assert reply.text == expected_text
    assert reply.status == "interrupted"


def test_finished_reply_is_complete(tmp_path: Path) -> None:
    with support_app(tmp_path, intact=True) as (app, expected_text):
        reply_id = app.ask("Explain the return policy")
        reply = app.read_saved_reply(reply_id)

    assert reply.text == expected_text
    assert reply.status == "complete"
