# Missions acceptance use case: project meeting brief

This is the manual runbook and the contract for `scripts/missions_acceptance.py`. It exercises one
bounded delegation from Core memory through Commander, Host and Missions back to Core. Run it only
against a disposable, empty PPMA data directory: the fixture is deliberately synthetic.

## Acceptance path

1. Start PPMA on loopback using the real Core and a configured Commander/dispatch Harness. Use
   `--data-dir` pointing at a fresh directory. Do not use `--profile fake` for a real Commander run.
2. Import the four records in `tests/fixtures/missions/meeting-brief-history.json` through the
   owner request box (`POST /_local/requests`) or the PPMA GUI. Wait for each ingestion to settle
   before sending the next. Record each returned request ID as H1–H4. This creates ordinary
   events and commits; do not edit the database or pre-create memory records.
3. Read the `about_me`, `internal`, or `project:starbridge` memory views and the diagnostic ledger.
   Confirm the active location is C, B is superseded, Lin's presentation is complete, and Zhou's
   data check remains pending. There must be no dispatch from H1–H4.
4. Send the task request in `scripts/missions_acceptance.py` (`REQUEST`) through the same request
   box. The user text deliberately does not repeat the history. Record its ID and correlate the
   ensuing committed decision and dispatch to it.
5. Follow the dispatch in Host/Missions trace by `task_id`, `dispatch_id`, and `attempt_id`. Verify
   committed authorization, proxy receipt, task-manager acceptance, executor start, Harness result,
   staged result, Core acceptance, handle release and workspace reclamation in that order.
6. Check the official artifact `meeting-brief.md`. It must state C, Lin's completed presentation,
   Zhou's pending data check and cite at least one imported history event ID. It must still exist
   after its temporary workspace is reclaimed.
7. Ask a follow-up question about the brief through `/_local/requests`. Confirm memory/ledger still
   identify the accepted brief and the pending data check. The follow-up must not start another
   dispatch. Restart PPMA on the same data directory and confirm the accepted result and artifact
   reference persist.

## Manual observations and compliance

Use the GUI for the two kinds of user input; all internal lifecycle evidence comes from the
owner-only ledger/API and the Host/Missions trace. `GET /_local/ledger?space=me&limit=10000` is a
committed-record diagnostic, not a full task execution trace. `GET /_local/status?space=me` shows
current activity, not proof of completed work. `GET /v0/spaces/me/dispatches` and
`GET /v0/spaces/me/dispatches/{dispatch_id}` show the Core's bounded dispatch status, not proof
that the new Missions proxy handled it.

| Observation | Expected evidence | Noncompliant when |
|---|---|---|
| History | Four request IDs and resulting committed facts; correction makes C current | Only HTTP 202; facts were written directly to storage; B remains current |
| Commander | A committed dispatch correlated to the final user request | PPMA merely answers in chat, or unrelated/old dispatch is counted |
| Handoff | Host control commit ref and matching task/dispatch/attempt IDs in the Missions trace | Only legacy Runtime dispatch evidence is present |
| Execution | Missions proxy, task manager and executor stages; Harness terminal result | No attempt, mismatched IDs, or result bypasses Missions |
| Result | Core accepted the staged result; artifact and sources remain readable | File exists but Core rejected/never received its result |
| Reclamation | Executor released; workspace removed after terminal acceptance | Workspace is deleted before accepted artifacts are preserved, or live process remains |
| Memory link | Follow-up sees the accepted brief and still-pending data check | Result is only in a log; memory says data check is complete |
| Restart | Committed task/result and artifact ref survive restart | Only process-local cache proves completion |

Pass requires every row. A missing trace, ambiguous correlation, timeout or inaccessible memory
view is a failed/blocked acceptance run, never a pass inferred from the final chat response.

## Running the Python acceptance driver

The driver can start an isolated `ppma serve` process itself or use a server you started manually.
It sends the history and task request, waits on the existing `/_local/settle` route, captures
ledger, memory and dispatch evidence, then validates the exported Missions trace. Use a configured
real model and an empty data directory for the full live run:

```powershell
$env:PPMA_OWNER_TOKEN = '<owner token for this disposable instance>'
$env:PPMA_MISSIONS = 'on'
uv run python scripts/missions_acceptance.py `
  --start-server `
  --data-dir .ppma/missions-demo-data `
  --port 18765 `
  --space me `
  --mission-trace .ppma/missions-demo/missions-trace.json `
  --output .ppma/missions-demo/acceptance-run
```

The server process is stopped at the end; its isolated data directory and report artifacts are
kept for inspection. The selected engine can be passed as `--agent <configured-agent>`; otherwise
the installation's normal engine configuration is used. To drive an already running server, omit
`--start-server`, pass `--base-url`, and provide the owner token in `PPMA_OWNER_TOKEN`.

The runner exits 0 only when its assertions pass. It writes `report.json`, `history-map.json`,
`ledger.json`, `ledger-final.json`, memory snapshots, dispatch data and `missions-trace.json` under
the output directory. Non-zero means failed or blocked; `report.json` records diagnostics. Use a
new output directory for every run.

### Host/Missions trace export contract

The integrated Host/Missions observer must write UTF-8 JSON at the path passed by
`--mission-trace`. Required minimum shape:

```json
{
  "task_id": "task id",
  "dispatch_id": "Core dispatch ULID",
  "attempt_id": "attempt id",
  "stages": [
    {"stage": "host_committed_control"},
    {"stage": "missions_proxy_received"},
    {"stage": "task_manager_accepted"},
    {"stage": "executor_started"},
    {"stage": "harness_completed"},
    {"stage": "result_staged"},
    {"stage": "core_accepted_result"},
    {"stage": "executor_released"},
    {"stage": "workspace_reclaimed"}
  ],
  "artifact": {
    "path": "meeting-brief.md",
    "content": "...rendered artifact text...",
    "source_event_ids": ["one imported request ID"],
    "exists_after_workspace_cleanup": true
  },
  "workspace": {"reclaimed": true}
}
```

This trace is a test observer export, not an authority or a substitute for Core commits. Until the
Host/Missions integration exposes these events and emits this trace, the runner intentionally
cannot report success. The exported stages must be derived from actual boundary/commit events and
share the same IDs; hand-authored trace JSON would invalidate the acceptance.

## Current implementation boundary

The integration/missions branch now contains the Host/Core integration and Missions observation
routes. The runner above still requires a separate observer export in the documented stage JSON
format; it does not produce that export automatically. The integration test in
`tests/api/test_missions_integration_loop.py` captures actual committed ledger, mission snapshots
and an export ZIP, which use a different schema and cannot be passed as `--mission-trace`.
Therefore this runner is a partial acceptance driver, not a standalone green CI acceptance job.
Never hand-author a successful trace to bypass this limitation.

## Scenario reservoir coverage

`tests/scenarios/missions-delegation` runs the request-box path nightly with the fake execution
profile: the owner's request wakes the Commander, its dispatch becomes a managed Mission, the Core
reviews the staged result, and a follow-up converse turn can read the artifact's download URL. Its
weekly sibling uses the same request box and a real `mission.run` engine while the Commander and
review stay deterministic; it asserts dispatch, completion, review and one real mission call, not
artifact visibility. Both assert committed Core/Missions records, not the observer trace above, so
they do not satisfy the `--mission-trace` contract or the real-engine north-star acceptance. Those
remain outstanding (#1492).
