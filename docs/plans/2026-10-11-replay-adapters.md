# Replay adapters (PPMA#54, slice 2)

Status: **implemented on `feat/demo-replay`** 2026-10-11. This is the record/replay slice of the
Route A fallback ladder (`docs/plans/2026-10-09-route-a-health-demo.md`, Goal: rung 2 — "the same
pipeline, with hand-written inference fixtures at the south ports ... and recorded dispatch results
at `Harness`"). It touches adapters only; the composition root (`bootstrap`, CLI, scenario assets)
wires the cassettes and owns the fixture files.

## Scope

Record/replay wrappers around the **existing south ports**, so a live rehearsal records real
inference and every later take replays it deterministically with no API call:

- `Decider` (`decide`), `Extractor` (`extract`), `Perceiver` (`perceive`), `Generator`
  (`generate` + `stream`), and `Harness` (`run`).
- A versioned JSON cassette with **strict Pydantic validation at load**.
- `record` delegates to a supplied inner port and appends the response; `replay` never touches the
  inner port.

Out of scope (owned by the composition root, not this slice): `bootstrap`/CLI wiring, output
cassette paths, scenario/director assets, the live rehearsal that records them, and any contract or
gateway-port change. No new dependency; no vendor SDK.

Honest gaps, stated rather than hidden:

- **Cross-take determinism is integration's job.** A request key is `sha256` of the port's semantic
  request fields, canonically serialised. Fields a take regenerates (a harness `dispatch_id`, a
  workspace path, budget, deadline) are runtime bindings, not identity; a caller whose pipeline
  varies other fields must pass an explicit key function and document it. There is deliberately no
  global "strip IDs/dates" switch.
- **Fixtures are not empirical calibration.** A hand-written record may be labelled with a
  `fixture` provenance adapter; replay copies the `calibrated` flag verbatim
  (`False` stays `False`) and never promotes it (invariant 10).
- **Streaming provenance is synthesised at record time** (the `Generator.stream` port returns only
  text deltas), so the record carries a configured source label plus the clock, not a model-reported
  one.

## Cassette format

One JSON document per cassette file, read and validated whole, written whole to a temp file and
moved into place with `os.replace` (atomic). `extra="forbid"` everywhere, so an unknown field is a
load error, not silently ignored.

```json
{
  "version": 1,
  "records": [
    {
      "port": "decide",
      "key": "<sha256 hex>",
      "task": "runtime.triage",
      "response": {
        "value": "attend",
        "probabilities": {"attend": 1.0, "noop": 0.0},
        "calibrated": true,
        "provenance": {"adapter": "jev", "model": "jev-1", "at": "2026-10-13T06:00:00Z"}
      }
    }
  ]
}
```

Records are keyed by `key`; a repeated key returns the record already stored (first write wins, so
concurrent identical requests agree), and a repeated key with a different record still raises
`ReplayConflict` at load. `version != 1` is a `CassetteError`.

Common invariants validated by the models: `Decision.value` is a key of `probabilities`;
`probabilities` are finite, in `[0, 1]` and sum to `1`; `confidence` is finite and in `[0, 1]` or
`None`; provenance `at` is timezone-aware.

## API

```python
from pathlib import Path
from ppma.adapters.cassette import CassetteStore, ReplayMiss, ReplayConflict, CassetteError
from ppma.adapters.models.replay import (
    ReplayDecider,
    ReplayExtractor,
    ReplayPerceiver,
    ReplayGenerator,
)
from ppma.adapters.harnesses.replay import ReplayHarness

# record a rehearsal (delegates to the real adapters)
cassette = CassetteStore.open(Path("assets/decide.json"), mode="record")
decider = ReplayDecider(cassette, inner=real_decider)
await decider.decide(DecideRequest(state, question, options, "runtime.triage"))

# replay a take (never touches real_decider)
cassette = CassetteStore.open(Path("assets/decide.json"), mode="replay")
decider = ReplayDecider(cassette)  # no inner needed
decision = await decider.decide(request)  # ReplayMiss if the request was never recorded

# caller-controlled normalisation of a take-varying field
decider = ReplayDecider(cassette, key=lambda r: request_key({**semantic(r), "state": "<stable>"}))
```

Every wrapper accepts `key=` (the default is the semantic key builder). `ReplayGenerator.stream`
raises `ReplayMiss` synchronously on replay; `ReplayHarness.run` rewrites the recorded
`dispatch_id` to the current envelope's id and materialises recorded artifacts into
`envelope.workspace` (relative, non-escaping paths only; content is verified against its recorded
`sha256`).

## Design

- `adapters/cassette.py` — errors, canonical JSON + `request_key`, the payload/record Pydantic
  models, and `CassetteStore` (async lock + `asyncio.to_thread` I/O, atomic save, first write wins).
- `adapters/models/replay.py` — the four model-port wrappers plus semantic key builders.
- `adapters/harnesses/replay.py` — `ReplayHarness`, artifact capture (read + hash) and
  materialisation (verify hash, safe relative path, no symlink traversal), budget/deadline
  short-circuit, and `dispatch_id` rebinding. Returns the real `DispatchResult` (a proposal; the
  Core still reviews it — invariant 4).

Replay provenance keeps `model`, `at` and `request_id` and prefixes `adapter` with `replay:`, so a
result identifies both the original source and the replay wrapper without a gateway-port change.
Usage is copied verbatim.

## Test-first steps

1. `tests/adapters/test_replay_cassette.py` — key ordering/determinism; round-trip; version, extra
   field, corrupt JSON; dedupe vs conflict; payload validation (sum-to-one, finite, confidence
   range, value-in-options, naive `at`).
2. `tests/adapters/test_replay_models.py` — each wrapper: replay hit, miss, provenance/calibrated
   preservation, schema mismatch, different state/options keys, concurrent record dedupe, custom
   key collision → conflict, stream record/replay and empty/missed stream.
3. `tests/adapters/test_replay_harness.py` — record delegates and captures; replay materialises
   artifacts into a fresh workspace and rebinds the dispatch id; missing/invalid artifact; absolute
   and `..` paths; symlink escape; budget/deadline short-circuit; replay never calls the inner.

All tests are offline (fake/inner adapters only, no secrets).

## Verification evidence

Tests were written before the modules existed, so the first run failed at collection
(`ModuleNotFoundError: ppma.adapters.cassette`); after the implementation the focused suite was
green, then the full gate:

```bash
uv sync --frozen
uv run --frozen pytest tests/adapters/test_replay_cassette.py tests/adapters/test_replay_models.py \
    tests/adapters/test_replay_harness.py -q     # 57 passed
make check RUN="uv run --frozen"                  # lint, types, arch, 627 tests, 31 conformance,
                                                  # contract drift + breaking checks
```

