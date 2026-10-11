# Hand-written inference fixtures

For suite authors, use the version-1 JSON format in
[`examples/demo-fixtures.json`](../examples/demo-fixtures.json). Each fixture has a readable
`id`, `beat`, south `port`, `task`, `trigger`, `inputs`, and typed `response`. No SHA256 keys
are required. Hash-keyed cassettes remain available for automated live-call recording.

`beat` groups fixtures for humans. It never drives matching or causes a PPMA command.
Matching requires the actual task, trigger, and inputs. Objects match recursively as exact
subsets; arrays match exactly, values match exactly, and `true` does not match `1`.
Missing matches raise `ReplayMiss`; ambiguous matches raise `ReplayConflict`, even if one
selector is more specific. Invalid responses, duplicate ids, and unknown fields are rejected.
Dates and identifiers are never silently removed. Authors may omit incidental object fields
from their selectors, while retaining all facts necessary to justify their inference.

The response schema is the existing south port payload in `adapters/cassette.py`:
`decide` has value/probabilities/calibrated/provenance; `extract` has
value/confidence/calibrated/provenance and a fixture-level `schema_name`; `generate` has
text/usage/provenance and optional method/chunks; `perceive` has description/entities/
confidence/calibrated/provenance; `harness` has outcome/report/evidence/artifacts/
proposed_delta/usage/provenance. A harness result is still a proposal reviewed by the Core.

Use `FixtureStore.open(path)` with the existing `ReplayDecider`, `ReplayExtractor`,
`ReplayGenerator`, `ReplayPerceiver`, or `ReplayHarness`. Supply an explicit semantic key
function using `fixture_request(task=..., trigger=..., inputs=...)`. This lets the adapter
present domain inputs clearly rather than requiring authors to reconstruct a full prompt.
For example, an adapter whose state already contains semantic JSON can wire:

```python
import json
from pathlib import Path
from ppma.adapters.fixtures import FixtureStore, fixture_request
from ppma.adapters.models.replay import ReplayDecider


def key(request):
    context = json.loads(request.state)
    return fixture_request(
        task=request.task,
        trigger=context["trigger"],
        inputs=context["inputs"],
    )

adapter = ReplayDecider(FixtureStore.open(Path("examples/demo-fixtures.json")), key=key)
```

For the checked-in example, task is `command.correctness`, trigger is
`{"type":"diet.meal_logged","source_app":"diet"}`, and inputs include
`{"over_target_count_this_week":3}`. A count of two deliberately misses. The response is
inference, never an app-facing command envelope. A hand-written calibrated fixture must be
declared and attributed as such; replay preserves the flag and cannot upgrade raw model
confidence. Tests execute this example's structure with the actual replay port wrapper.

Demo CLI wiring and task-specific context builders are integration work; this format and API
are usable independently now. The first format proposal was posted on
[PPMA#54](https://github.com/Jianyu010/PPMA/issues/54#issuecomment-6110275348).
