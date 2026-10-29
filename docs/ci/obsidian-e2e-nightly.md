# Obsidian real-app Nightly: trusted runner setup (Part of #1708)

The existing `live-model` Nightly runs a real model on synthetic cases. The
`live-app-e2e` lane is separate: it must not report PASS until a real Obsidian
app-origin event, PPMA decision/command, connector `command.outcome`, and
independent Obsidian readback all correlate to the same SHA and scenario.

## Owner provisioning on the actual `ppma-gate` Nightly executor

1. Install and run **Obsidian** with a graphical session on the machine that
   executes `live-app-e2e`, not just on the GitHub runner's jump host. Do not
   substitute a Markdown-only temp directory or the fake/record/replay backend.
2. In that Obsidian instance, create/open a **dedicated disposable test Vault**
   (never the personal/production Vault). It must contain `.obsidian/`.
3. Explicitly mark only that Vault as approved for test writes. On the runner,
   place a plain UTF-8 file named `.ppma-e2e-test-vault` in its root containing
   exactly `PPMA_OBSIDIAN_E2E_TEST_VAULT_V1` and one final newline. No script
   auto-creates this marker or scans a personal Vault.
4. Set repository variable `LIVE_APP_E2E_OBSIDIAN_VAULT` to its **absolute local
   path as seen by the actual runner**. Register a dedicated runner label and
   point `LIVE_APP_E2E_RUNNER` to its JSON labels, e.g.
   `["self-hosted","ppma-gate","obsidian-e2e"]`, to prevent the job landing on
   another generic runner. Set `LIVE_APP_E2E_ENABLED=true` only when that
   installation and Vault are intentionally provisioned. Do not
   store access tokens in variables or artifacts. Keep any model budget/approval
   and real-app connector credentials in the separate authorized Nightly path.

The Nightly `live-app-e2e` job now performs a **read-only** preflight. It checks
the configured Vault, symlinks, the marker, the Obsidian executable and the
GUI environment; its redacted `preflight.json` explains the first blocker. The
probe never reads note contents, launches an app, writes a note, sends a request,
or claims execution. Even when `ready=true`, the canonical `report.json` stays
**BLOCKED** until the separately authenticated real-app executor is implemented
and proven on the trusted machine. This is an explicit Stage-B dependency, not
an E2E completion claim.

Two runner-service facts decide whether that preflight is usable rather than
merely strict, and both are answered instead of guessed (#1708 review):

- **The executable is found off `PATH`.** A self-hosted runner service does not
  inherit the desktop session's `PATH`, so `which obsidian` fails on a machine
  that has Obsidian. The probe then checks the usual install locations
  (`/opt/Obsidian/obsidian`, `/usr/bin`, `/usr/local/bin`, `/snap/bin`,
  `~/.local/bin`, `~/Applications/Obsidian*.AppImage`, macOS
  `/Applications/Obsidian.app/Contents/MacOS/Obsidian`). Set
  `LIVE_APP_E2E_OBSIDIAN_BIN` to an absolute path to pin it exactly; a pin that
  does not name an existing executable file (a typo, a directory, a path left
  behind after an uninstall) is not trusted, and the probe falls back to
  discovery, so a stale variable cannot decide the answer in either direction.
- **A live display server is told apart from a display *this process* may open.**
  `DISPLAY`/`WAYLAND_DISPLAY` only count when their socket really exists (local
  X socket under `/tmp/.X11-unix`, or a Wayland socket in `XDG_RUNTIME_DIR`).
  With no such variable but a live X/Wayland socket on the machine, the code is
  `gui_not_in_environment` — the machine has a desktop, the runner service must
  be given the variables — which is a different action from `gui_unavailable`
  (no graphical session on the machine at all).

Only the Vault itself must be a real directory: a symlinked *ancestor* (macOS'
`/tmp`, a home on another mount) is an ordinary layout and no longer rejected,
while a symlinked Vault, `.obsidian` directory or marker file still is.

`#988`'s `e2e-plan`/`e2e-evidence` are a different, Issue-targeted Stage-B
route. They remain gated by `E2E_NIGHTLY_ENABLED`, `E2E_NIGHTLY_ISSUE`, Stage-A
eligibility, and budget policy. Enabling the Obsidian preflight does not and
must not bypass those requirements.

## On-demand Stage-B checks (Issue #988)

The `e2e-plan`/`e2e-evidence` Nightly jobs are **opt-in**, not required
release checks. A gray *skipped* job does not mean a passing end-to-end test.

- Scheduled Nightly: the repository owner must set
  `E2E_NIGHTLY_ENABLED=true` and a valid `E2E_NIGHTLY_ISSUE` in repository
  variables. The Stage-A inventory, exact fingerprint, issue eligibility,
  per-target cap, and execution receipt remain mandatory.
- Manual diagnostic: the two explicitly authorized PPMA operators
  `Jianyu010` and `lh913137941` can use
  **Actions → Nightly → Run workflow**, branch `main`, `night=true`,
  `e2e_issue=<Stage-A-eligible Issue number>`, `e2e_route=offline-check`,
  `e2e_max_calls=10`, and `e2e_allow_live=false`. This runs a
  *zero-model-spend* Stage-B check even when scheduled Stage-B is disabled.
  Other dispatch actors and ordinary `night=false` dispatches cannot
  override Stage-B admission via these inputs.
- `synthetic-soak` is a separate **paid** route and requires an explicit
  `e2e_allow_live=true` plus a bounded model-call ceiling (1–60);
  without both, the planner returns BLOCKED. No input can authorize an
  unimplemented real-app or Windows route. A real connector ACK and app
  readback are still required to prove `live-app-e2e`.

The `night` job itself is a scheduled-only duplicate guard and is normally
*skipped* in an authorized manual Nightly. If Stage-B has not been enabled
or its Issue target is ineligible, `e2e-plan` is skipped or BLOCKED and
`e2e-evidence` must remain NOT_RUN. The dashboard shows those states
explicitly; neither is a passing E2E result.
