"""Downloaded cases drive real SDK chunks and the unchanged application assertions."""

import json
from pathlib import Path

import pytest
import test_saved_reply as saved_reply
from case_data import read_case
from openai import DefaultHttpxClient, OpenAI
from stream_provider import serve_stream

CASE = {
    "version": 1,
    "protocol": "openai.chat.completions.sse",
    "status": 200,
    "events": ["assistant_role", "text_delta", "text_delta"],
    "termination": "clean_http_end_before_finish_and_done",
}


def write_case(tmp_path: Path, value: object) -> Path:
    path = tmp_path / "downloaded.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


@pytest.mark.parametrize("intact", [False, True])
@pytest.mark.parametrize(
    ("events", "text", "roles"),
    [
        (["text_delta"], "Partial reply", [None]),
        (["assistant_role", "text_delta"], "Partial reply", ["assistant", None]),
        (CASE["events"], "Partial reply", ["assistant", None, None]),
        (["assistant_role_text_delta"], "Partial reply", ["assistant"]),
        (
            ["assistant_role_text_delta", "text_delta", "text_delta"],
            "Partial sample reply",
            ["assistant", None, None],
        ),
    ],
)
def test_downloaded_labels_preserve_real_sdk_order_count_and_neutral_text(
    tmp_path: Path, intact: bool, events: list[str], text: str, roles: list[str | None]
) -> None:
    path = write_case(tmp_path, {**CASE, "events": events})
    with (
        serve_stream(path, intact=intact) as base_url,
        OpenAI(
            base_url=base_url,
            api_key="loopback-test-only",
            max_retries=0,
            http_client=DefaultHttpxClient(trust_env=False),
        ) as client,
    ):
        chunks = list(
            client.chat.completions.create(
                model="fixture", messages=[{"role": "user", "content": "safe"}], stream=True
            )
        )

    prefix = chunks[:-1] if intact else chunks
    assert len(prefix) == len(events)
    assert [chunk.choices[0].delta.role for chunk in prefix] == roles
    assert "".join(chunk.choices[0].delta.content or "" for chunk in prefix) == text
    assert [bool(chunk.choices[0].delta.content) for chunk in prefix] == [
        event != "assistant_role" for event in events
    ]
    assert chunks[-1].choices[0].finish_reason == ("stop" if intact else None)


@pytest.mark.parametrize("relative", [False, True])
@pytest.mark.parametrize("intact", [False, True])
def test_environment_case_reaches_the_saved_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: bool, intact: bool
) -> None:
    path = write_case(
        tmp_path, {**CASE, "events": ["assistant_role_text_delta", "text_delta", "text_delta"]}
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPANLIGHT_STREAM_CASE", path.name if relative else str(path))

    with saved_reply.support_app(tmp_path, intact=intact) as (app, expected_text):
        reply_id = app.ask("safe")
        reply = app.read_saved_reply(reply_id)

    assert expected_text == "Partial sample reply"
    assert reply.text == "Partial sample reply"
    assert reply.status == ("complete" if intact else "interrupted")


@pytest.mark.parametrize("path", ["missing.json", "", "."])
def test_explicit_invalid_environment_path_never_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPANLIGHT_STREAM_CASE", path)
    with pytest.raises(OSError), saved_reply.support_app(tmp_path, intact=False):
        pytest.fail("An invalid case path started a provider")


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        {**CASE, "version": True},
        {**CASE, "version": 1.0},
        {**CASE, "status": 200.0},
        {**CASE, "unexpected": "private"},
        {key: value for key, value in CASE.items() if key != "status"},
        {**CASE, "protocol": "other"},
        {**CASE, "termination": "other"},
        {**CASE, "events": []},
        {**CASE, "events": ["assistant_role"]},
        {**CASE, "events": ["assistant_role", "assistant_role", "text_delta"]},
        {**CASE, "events": ["text_delta", "assistant_role_text_delta"]},
        {**CASE, "events": ["tool_delta"]},
        {**CASE, "events": [None]},
        {**CASE, "events": ["text_delta"] * 65},
        {**CASE, "events": "text_delta"},
    ],
)
def test_untrusted_case_schema_is_closed_and_bounded(tmp_path: Path, value: object) -> None:
    path = write_case(tmp_path, value)
    with pytest.raises(ValueError), serve_stream(path, intact=False):
        pytest.fail("An invalid case started a provider")


@pytest.mark.parametrize(
    "content",
    [
        b"not JSON",
        b"\xff",
        b" " * 65537,
        json.dumps(CASE).encode().replace(b'"version": 1', b'"version": 1,"version": 1'),
        b'{"version":NaN}',
        b"[" * 1500 + b"0" + b"]" * 1500,
    ],
)
def test_malformed_or_oversize_case_never_starts_a_provider(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "invalid.json"
    path.write_bytes(content)
    with pytest.raises(ValueError), serve_stream(path, intact=False):
        pytest.fail("An invalid case started a provider")


def test_case_file_accepts_the_exact_byte_limit(tmp_path: Path) -> None:
    payload = json.dumps({**CASE, "events": ["text_delta"]}).encode()
    path = tmp_path / "boundary.json"
    path.write_bytes(payload + b" " * (65536 - len(payload)))

    case = read_case(path)

    assert case.events == ("text_delta",)
    assert case.expected_text == "Partial reply"


def test_maximum_event_count_renders_every_text_delta_nonempty(tmp_path: Path) -> None:
    path = write_case(tmp_path, {**CASE, "events": ["text_delta"] * 64})
    with (
        serve_stream(path, intact=False) as base_url,
        OpenAI(
            base_url=base_url,
            api_key="loopback-test-only",
            max_retries=0,
            http_client=DefaultHttpxClient(trust_env=False),
        ) as client,
    ):
        chunks = list(
            client.chat.completions.create(
                model="fixture", messages=[{"role": "user", "content": "safe"}], stream=True
            )
        )

    assert len(chunks) == 64
    assert chunks[0].choices[0].delta.content == "Partial "
    assert chunks[-1].choices[0].delta.content == "reply"
    assert [chunk.choices[0].delta.content for chunk in chunks[1:-1]] == ["sample "] * 62
