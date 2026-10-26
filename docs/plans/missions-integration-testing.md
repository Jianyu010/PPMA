# Missions integration testing

Target branch: `integration/missions`. Part of #1030 and #1152; follows #1290 and #1311.
The owner has taken over the combined integration scope. This change connects the default
bootstrap, rather than requiring a hand-assembled fake peer.

Since PR #1477 the managed stack is opt-in: set `PPMA_MISSIONS=on`. The default/off path keeps
legacy dispatch and preserves managed attempts without replay. The integration suite explicitly
opts in; `tests/bootstrap/test_missions_rollout.py` covers default, off, on and safe rollback.

## Offline acceptance

```powershell
uv sync --locked
uv run pytest tests/api/test_missions_integration_loop.py -q
uv run pytest tests/mission_contract tests/core/mission_control tests/core/facade/test_mission_messages.py tests/runtime/test_mission_story_decision.py tests/missions/test_protocol_inbox.py -q
```

The first suite uses real bootstrap, SQLite, owner HTTP endpoints, Core commit and report review,
with fake model/execution ports. It proves one launch, durable artifact storage before workspace
cleanup, pause/input buffering/new-attempt resume, fenced revoke with physical stop, paused-only
specification changes and stale revision rejection, and a fresh Host retaining unknown execution
without relaunch or resource release. It does not call a model or prove a vendor CLI capability.
Run `make check` on Linux for the full gate, including executable-mode and symlink tests.

## Manual local run

Use an isolated directory; normal app events and Commander approval create tasks:

```powershell
$env:PPMA_MISSIONS = 'on'
uv run ppma serve --data-dir .ppma/missions-integration --agent claude-code
```

Use the server's configured owner token. In a second PowerShell window:

```powershell
$missionHeaders = @{ Authorization = "Bearer $env:PPMA_OWNER_TOKEN" }
$missionBase = 'http://127.0.0.1:8765'
$missionTasks = Invoke-RestMethod "$missionBase/_local/missions?space=me" -Headers $missionHeaders
$missionTask = $missionTasks | Where-Object lifecycle -eq running | Select-Object -First 1
$missionBody = @{ task_revision = $missionTask.task_revision; owner_epoch = $missionTask.owner_epoch }
Invoke-RestMethod "$missionBase/_local/missions/$($missionTask.task_id)/control/pause?space=me" -Method Post -Headers $missionHeaders -ContentType application/json -Body ($missionBody | ConvertTo-Json -Depth 10)
```

If `PPMA_OWNER_TOKEN` is set when the server starts, it configures server authentication too.
Otherwise read `~/.config/ppma/setup-token` (or your configured engine settings directory's
`setup-token`) into the client shell variable. Use the same token as that server. App tokens cannot call these endpoints.

Re-read snapshots after every operation. Pause first reports `pausing`; wait for `paused` and
`execution=stopped` before resuming. Submit `resume` with the new revision/epoch and check a new
`dispatch_id`/`attempt_id`. Submit `revoke` and check epoch increases immediately; resource release
requires confirmed execution stop. A `200` control response is acceptance, not stop confirmation.

For routing, submit `grant` with a finite `matcher` and future `expires_at`, then use the returned
scope ID in `route-request` with `operation=install`, that matcher and a reason. Only events after
the Core-committed boundary are eligible unless an explicit historical grant/range exists. While
paused, post matching events through the normal app messages endpoint; pending count grows.
Resume and inspect the new attempt's assigned context. Events are never re-ingested as app facts.

For `update`, include `spec` while paused, e.g. `{"tool_scope": []}`. The task workspace and files survive pause; cleanup requires terminal task state. Attempts keep their original
spec; changes apply to the next explicitly resumed attempt. Unknown fields, wider tool scopes,
engine/model overrides and changes to work identity are refused.

## Conservative backend behavior

- No live injection is advertised; running inputs remain pending for a later authorized turn.
- Missing handles after a crash remain `unknown`, with resource locks retained. Restarts cannot
  replay an already claimed attempt. Operator reconciliation is required when the backend has no
  persistent inspectable handle; do not edit SQLite to fake a stop.
- Resume refuses envelopes with cost/token caps when prior spending cannot be reconciled, and
  expired deadlines. It does not reset a consumed budget.
- Model assertions that an input was processed are not proof. Remaining unconsumed input returns
  to normal Core consideration on completion/revoke through a correlated wake.
- Shared internal protocol snapshot fields are extended; deploy the Host/Core/Missions code
  together. This is not a public contracts package version change.

The older restart/workspace tests explicitly exercise pre-managed legacy dispatch compatibility.
They do not authorize replaying a managed attempt after loss of its process handle.
