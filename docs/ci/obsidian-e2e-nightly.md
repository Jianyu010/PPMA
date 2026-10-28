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

`#988`'s `e2e-plan`/`e2e-evidence` are a different, Issue-targeted Stage-B
route. They remain gated by `E2E_NIGHTLY_ENABLED`, `E2E_NIGHTLY_ISSUE`, Stage-A
eligibility, and budget policy. Enabling the Obsidian preflight does not and
must not bypass those requirements.
