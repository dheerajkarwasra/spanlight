# Regression test for an interrupted streamed reply

This example sends a question through the official OpenAI Python client to a loopback HTTP server. The example support app commits the reply to a temporary SQLite database. Each test opens a fresh database connection to read the saved text and status.

With `SPANLIGHT_STREAM_CASE` unset, the [hand-authored case](interrupted.json) describes an assistant role followed by two text deltas. Both responses contain `Partial reply`. The interrupted case ends the HTTP body after the second delta. The intact control also sends a choice with `finish_reason="stop"` and the SSE `[DONE]` marker.

## Run the fixed handler

From the repository root, install the locked SDK development dependencies once.

```sh
uv sync --frozen --project sdks/python
```

Run the pair locally. Tests use an ephemeral port on `127.0.0.1`, a dummy credential and disposable storage.

```sh
sdks/python/.venv/bin/python -m pytest -q examples/stream_regression/test_saved_reply.py
```

Both tests should pass. The fixed handler defaults the saved status to `interrupted` and marks a text reply `complete` once it receives `stop`.

## Use a downloaded production case

Enable structural capture on the gateway before the incident occurs. The download contains fixed labels for the frames the gateway sent. During replay the fixture preserves their order and supplies neutral text.

Open the interrupted span in the trace inspector. The page URL contains the project and trace IDs. Choose **Copy span ID** in the inspector. Substitute those IDs into this path and open it in the same signed-in browser.

```text
https://<your-spanlight-host>/api/v1/projects/<project-id>/traces/<trace-id>/spans/<span-id>/stream-case
```

The route needs the **member, admin or owner** role and `export:create`. For a command-line download, use a personal access token with the **write** scope belonging to such a member. Project ingest keys and gateway keys cannot download it. Set `SPANLIGHT_HOST`, `SPANLIGHT_PROJECT_ID`, `SPANLIGHT_TRACE_ID`, `SPANLIGHT_SPAN_ID` and `SPANLIGHT_TOKEN` in your shell. Keep shell tracing off so the token is not printed.

Run these commands from the repository root.

```sh
stream_case_dir=$(mktemp -d) &&
curl --fail --silent --show-error \
  --header "Authorization: Bearer $SPANLIGHT_TOKEN" \
  --output "$stream_case_dir/stream-case.json" \
  "$SPANLIGHT_HOST/api/v1/projects/$SPANLIGHT_PROJECT_ID/traces/$SPANLIGHT_TRACE_ID/spans/$SPANLIGHT_SPAN_ID/stream-case" &&
  export SPANLIGHT_STREAM_CASE="$stream_case_dir/stream-case.json" &&
  env -u SPANLIGHT_TOKEN sdks/python/.venv/bin/python -m pytest -q \
    examples/stream_regression/test_saved_reply.py
```

The unique directory and `&&` chain prevent a failed download from replaying an older case. A `409 STREAM_CASE_UNAVAILABLE` means that the selected span has no usable trusted evidence. A missing or inaccessible span returns `404`. After a successful download, the local tests use a dummy credential and loopback HTTP.

For a browser download, set the path in the shell you will use for both runs.

```sh
export SPANLIGHT_STREAM_CASE="$HOME/Downloads/stream-case.json"
sdks/python/.venv/bin/python -m pytest -q examples/stream_regression/test_saved_reply.py
```

The path may be absolute or relative to the shell's current directory. An explicitly set missing, empty or invalid path fails before the fixture starts. The reader rejects unknown fields, malformed JSON, unsupported schema versions or protocols, files over 64 KiB, and unsupported event sequences. V1 supports up to 64 events. An optional assistant role can share the first frame with text. Every subsequent frame carries text, and the full sequence must include at least one text-bearing frame.

Every recorded text-bearing frame gets nonempty stand-in text. One gets `Partial reply`. Two get `Partial ` and `reply`. For larger counts, the fixture inserts `sample ` between those fragments. A combined role-and-text frame followed by two text frames gives `Partial sample reply`. Both tests use the same sequence and expected text. The application saves no original incident text.

## Reproduce the old behavior

Apply the included [old-handler patch](old-handler.patch) to a temporary copy. It changes only the example application. Use the same interpreter, selected case, provider fixture and tests for both runs. Leave `SPANLIGHT_STREAM_CASE` set to the downloaded file to test that case on both revisions. The example defaults to the hand-authored demo when the variable is unset.

```sh
example_dir=examples/stream_regression
export SPANLIGHT_STREAM_CASE="${SPANLIGHT_STREAM_CASE-$PWD/$example_dir/interrupted.json}"
old_dir=$(mktemp -d) &&
cp "$example_dir"/*.py "$old_dir/" &&
patch -d "$old_dir" -p1 < "$example_dir/old-handler.patch" &&
env -u SPANLIGHT_TOKEN sdks/python/.venv/bin/python -m pytest -q "$old_dir/test_saved_reply.py"
```

Expect one failure and one pass. The interrupted test reads `complete` from SQLite where it expected `interrupted`. The intact control still reads `complete`. An error binding the loopback socket means the run could not exercise either behavior.

To use the harness for another application, change the `support_app` fixture helper in [the test file](test_saved_reply.py) to inject the local model endpoint and an isolated store into that application's real entry point. The helper supplies the expected stand-in text independently of the saved reply. Keep the readback and status assertions in the test. Run both cases against the incident revision and the fix with the same downloaded bytes, adapter, test and compatible dependency lock. A setup error, skipped test or missing fixture is not the expected failing persistence assertion.
