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
which only collects `conformance/tests/` — the self-tests — plus the core `tests/`).

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `PPMA_BASE_URL` | *(unset → skip)* | Backend URL the suite runs against. |
| `PPMA_TOKEN` | `conformance` | Static bearer token sent on every request. |
| `PPMA_CONFORMANCE_TIMEOUT` | `10` | Seconds to wait for something to arrive on a stream before giving up / skipping. |

## MUST vs behavioural checks

- **MUST** checks (`test_auth`, `test_manifest`, `test_messages`, `test_reads`, `test_converse`,
  `test_stream`): any compliant backend passes; a failure is a contract violation.
- **Behavioural** checks (`test_behaviour`, the resume and framing cases in `test_stream`): they
  need the backend to *emit* something (a `ppma.memory_updated` event, a command, two streamed
  messages). If nothing arrives within the timeout they `pytest.skip` with a reason, because a
  backend is not obliged to react to arbitrary input.

## Layout

- `src/ppma_conformance/` — the suite: `client.py` (thin httpx wrapper, one method per
  `operation_id`), `sse.py` (pure SSE parser), `builders.py` (valid events / manifest helpers),
  `suite/` (tests + fixtures).
- `tests/` — self-tests for the helpers (SSE parser, builders, client), run in `make check` with
  no network.
