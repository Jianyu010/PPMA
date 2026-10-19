# Session reuse experiment (#784)

This experiment asks when a mission should **resume** its agent session instead of starting
**fresh**, and whether a **fresh session plus a short handoff note** gets the same benefit. It is
live-only: it calls a real model through `opencode` and spends tokens. It never runs in
`make check`. Only the offline verifier test (`tests/test_session_experiment.py`) does.

## Design

- **Five lanes**: `code` (fix an invoicing package), `trip` (a constrained Kyoto itinerary),
  `course` (grades from a syllabus policy), `health` (a meal plan within targets) and `mail` (triage an inbox by
  rules). Each lane's workspace holds `project/`, `sibling/` (another project in the same
  domain) and `other/` (the next lane's sibling project).
- **Seed**: one fresh session does the lane's seed task in `project/`. Its session id and the
  workspace after it (the snapshot) are kept.
- **Handoff note**: a fork of the seed session writes a note of at most 200 words. That costs one
  extra call per lane.
- **Follow-ups at four relevance grades**: `same_task` (a change to the seed's own output),
  `same_project` (a new task on the same files), `same_domain` (the sibling project) and
  `unrelated` (another domain).
- **Three arms per follow-up**, each from the same snapshot, in shuffled order:
  - `resume`: `opencode run --session <seed> --fork`. Each follow-up gets the seed's history
    and no other follow-up's.
  - `fresh`: a new session with the follow-up prompt alone.
  - `handoff`: a new session with the handoff note before the prompt.
- **Prompts are self-contained.** They name every path, as a PPMA dispatch envelope would, so the
  fresh arm is not disadvantaged by a terse "now do X".
- **Success** is checked by code, not by a model. Hidden unit tests check the code tasks. The
  other tasks are checked for exact constraints or values computed from the fixture data, for
  example the itinerary rules or the grade rows. There is no LLM judge.
- **Metrics** come from opencode's `step_finish` events: uncached input (`input`), cache read and
  write, output and reasoning tokens, steps (model turns), tool calls, and wall time.

## Run

On a machine with `opencode` and the model configured (hp-laptop: `csi-provider`), from the
repository root, start one process per lane:

```bash
for l in code trip course health mail; do
  python3 -u -m scripts.session_experiment.harness --lane $l --out OUT --model GLM-5.3 --reps 2 &
  sleep 10   # opencode's local DB rejects simultaneous starts
done; wait
python3 -m scripts.session_experiment.report OUT --hit-price 0.1
```

Each lane writes `OUT/<lane>/results.jsonl`, a raw event log per run in `logs/`, the handoff
note and the snapshot. `--cap` (default 6M uncached-input + output tokens over all lanes) stops
new runs once the cap is reached. A session is tied to the folder it was created in, so all of a
lane's arms run one after another in that lane's folder. The folder is restored from the
snapshot before each run.

## Caveats

- One model per run. The results are for that model and gateway, whose cache behaviour decides
  the hit share.
- Two repetitions per cell, which is small. Read the success columns as counts, not rates.
- The seed sessions are short (a few steps), like a single mission. Longer histories make resume
  costlier and are not measured here.

## Layered-delta probe (`delta_layers.py`)

This probe measures what a Worker's next input costs when the surface has changed since that
Worker's last input. It uses direct model calls with no tools: three Workers, a surface of about
7.6k tokens and 14 committed deltas. Each input asks for the current values of facts that several
deltas changed. The Worker's note holds the old values, as a trap. Three layouts are compared:
- the Worker's stored transcript plus its new deltas;
- a delta chain shared by all Workers, starting from the oldest watermark;
- the current full surface plus the note.

Results are on #786.

```bash
python3 -m scripts.session_experiment.delta_layers --url http://127.0.0.1:18081/v1 --model GLM-5.3 --reps 3 --out OUT.jsonl
```
