# ppma-conformance

Black-box tests of the north contract over HTTP. Any backend that passes may serve the apps:
real PPMA, a Route-A agent backend, an Orbit facade. It talks HTTP only to `PPMA_BASE_URL` and
never imports `ppma` (enforced by import-linter); it may import `ppma_contracts` to validate
response bodies.

## Run

```bash
PPMA_BASE_URL=http://localhost:8000 uv run pytest --pyargs ppma_conformance.suite
```

The suite is skipped cleanly when `PPMA_BASE_URL` is unset (so it never slows down `make check`,
which only collects `conformance/tests/` — the self-tests — plus PPMA's `tests/`).

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `PPMA_BASE_URL` | *(unset → skip)* | Backend URL the suite runs against. |
| `PPMA_TOKEN` | `conformance` | Static bearer token sent on every request. |
| `PPMA_CONFORMANCE_TIMEOUT` | `10` | Seconds to wait for something to arrive on a stream before giving up / skipping. |
| `PPMA_CONFORMANCE_ROTATION_GRACE` | *(unset → skip)* | Seconds of token-rotation grace the backend was started with (strict mode). Set, the suite checks a rotated token turns 401 once it ends; `scripts/conformance_serve.py` sets it to 2 with the backend's `PPMA_ROTATION_GRACE_SECONDS`. |

## MUST vs behavioural checks

- **MUST** checks (`test_auth`, `test_manifest`, `test_messages`, `test_reads`, `test_converse`,
  `test_stream` — including `test_stream_without_cursor_replays_from_start` — and
  `test_user_correction_updates_memory` in `test_behaviour`): any compliant backend passes; a
  failure is a contract violation. These cover obligations a backend must honour without being
  prompted: accepting and propagating a `user.correction` (§4), and replaying the stream from the
  ledger start when no `Last-Event-ID` is given (§8).
- **Behavioural** checks (`test_commands_are_complete_and_explainable` in `test_behaviour`, and
  the resume and framing cases in `test_stream`): they need the backend to *react to arbitrary
  input* (issue a command for a `user.request`, deliver two streamed messages). If nothing arrives
  within the timeout they `pytest.skip` with a reason, because a backend is not obliged to react to
  arbitrary input.

## Layout

- `src/ppma_conformance/` — the suite: `client.py` (thin httpx wrapper, one method per
  `operation_id`), `sse.py` (pure SSE parser), `builders.py` (valid events / manifest helpers),
  `suite/` (tests + fixtures).
- `tests/` — self-tests for the helpers (SSE parser, builders, client), run in `make check` with
  no network.
