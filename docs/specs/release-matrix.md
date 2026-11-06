# PPMA #1288 — report-only release matrix v1

The accepted cadence target is now regression-scenarios §17 / ADR-0021 Amendment 20 (#2038),
delivered by M4 mechanisms (#2039/#2040/#2052–#2054) and M6 scenario content
(#2041–#2051/#2055/#2061). #2055 integrates the required installer/control and provider/backend
proofs with #1288. The v1 implementation described here remains report-only and is not complete
cadence assurance.

`docs/specs/release-matrix-v1.json`, `scripts/ci_release_matrix.py` and
`tests/ci/test_ci_release_matrix.py` are an **offline, report-only** foundation for the biweekly
release matrix, not an installed release workflow. The module makes no network or model call,
reads no GitHub token, writes no ref, opens no PR and changes no status: every report says
`release_allowed: false`, and the policy in the manifest is marked `proposed`.

`release-matrix-v2.json` is a proposed, report-only successor: it retains the v1 rows and adds
the Windows `desktop-install-and-controls` manual checklist as a required row, pinned to its
current case hash. A missing or stale sign-off blocks that row. This does not authenticate a
signer or bind the matrix to a release; those remain prerequisites for the #1288 evidence reader.
Each v2 manual row declares the number of checklist boxes; a PASS requires each numbered box
exactly once. Tests check these counts against the corresponding case files. The existing v1
demonstration continues to use v1 and is not evidence for v2; v1 does not enforce completeness.

## Run

```sh
python3 scripts/ci_release_matrix.py --manifest docs/specs/release-matrix-v1.json \
    --candidate <40-hex-sha> [--receipts DIR] [--signoffs DIR] [--frozen-at ISO] [--out PATH]
python3 -m pytest -q tests/ci/test_ci_release_matrix.py
```

`--receipts` reads `*.json` #988 receipts and `--signoffs` reads `*.yaml` spec §6 sign-offs, both
at any depth below the named directory, because §7.3 nests them under scenario and case. The
exit code is always 0: the verdict lives in the JSON body and in the final
`<STATE>: <reason> (report-only; no release is authorized)` line. No exit code, artifact or
status is a release permission.

## The Weekly lane

`cadence-evidence.yml` runs a `release-matrix` job after `candidate-inputs` on the authenticated
`main` run. It fetches this reader and `release-matrix-v1.json` at the candidate SHA, runs them
with no receipts and no sign-offs (the executor and the owner supply those out of band), and
uploads `report.json` as `release-matrix-<candidate sha>-<run id>-<attempt>`. The job is
`continue-on-error`, no other job needs it, and an embedded guard refuses any report that is not
`report_only: true`, `release_allowed: false` and bound to the candidate SHA; the upload is
conditioned on that guard passing, so a refused report is never published. With no evidence the
two Linux rows are `NOT_RUN` but the required Windows sign-off is `BLOCKED` ("How a row is
judged"), so the published aggregate verdict is `BLOCKED` — evidence of absence, never a PASS.
Feeding that verdict into the #527 release PR still needs #1283 and stays open.

## The manifest

| Key | Rule |
| --- | --- |
| `schema` | exactly `ppma-release-matrix-v1` |
| `revision` | `v<N>`, a new revision per matrix change; the report embeds its SHA-256 |
| `policy` | `status: proposed`, `issue: 1288`, `decided_by: 1283` — any other policy refuses the manifest |
| `rows` | at least one row, and at least one **required Windows** row (D10) |

Every row is one cell of the cross-platform/backend matrix:

| Field | Rule |
| --- | --- |
| `id` | stable lower-case slug, unique; the report keys rows by it |
| `platform` | `linux`, `macos` or `windows` |
| `backend` | `openai-compat`, `claude-code`, `jiuwenswarm` or `fake` |
| `required` | boolean; a `macos` row may not be required (D10) |
| `native_display` | boolean; a native desktop claim requires `windows`, an `interactive-desktop` session, and a desktop route; a `linux` row may not claim one |
| `evidence` | `{kind: e2e-receipt, route}` or `{kind: manual-signoff, case, case_hash}` — exactly those keys |
| `executor.session` | `interactive-desktop` or `headless`, and the route must be able to prove it: `windows-native`/`gui-windows` are desktop, `offline-check`/`synthetic-soak` are headless; a manual checklist is always desktop |
| `timeout_seconds`, `max_calls` | positive bounds; a `fake` row spends `0` calls; an automated row's receipt must fit inside both |
| `agent`, `model` | pinned for every live backend; absent for `fake` |

An unknown key anywhere is a refusal, never a warning, so a typo cannot quietly drop a row from
the matrix. `case_hash` is the §5.4 hash of the manual checklist; a sign-off for another hash is
`STALE`, so editing the checklist moves the row instead of silently reusing old evidence.

## The v1 matrix

| Row | Platform | Backend | Required | Evidence |
| --- | --- | --- | --- | --- |
| `linux-offline-check` | linux | fake | yes | #988 receipt, `offline-check` route |
| `linux-synthetic-soak` | linux | openai-compat (`openai` / `DeepSeek-V4.1-Flash-1017`) | yes | #988 receipt, `synthetic-soak` route |
| `windows-semester-trace` | windows | openai-compat | yes | §6 sign-off, `core-confidence/semester-long-trace` |
| `macos-semester-trace` | macos | openai-compat | no | same sign-off, reported only (D10) |
| `windows-install-and-controls` | windows | openai-compat | yes | §6 sign-off, `core-confidence/desktop-install-and-controls` |
| `macos-install-and-controls` | macos | openai-compat | no | same sign-off, reported only (D10) |
| `windows-native-questions-notifications` | windows | openai-compat | yes | §6 sign-off, `core-confidence/native-questions-notifications-focus` (#2055) |
| `macos-native-questions-notifications` | macos | openai-compat | no | same sign-off, reported only (D10) |
| `windows-chat-mission-publication` | windows | openai-compat | yes | §6 sign-off, `core-confidence/chat-mission-publication` (#2055) |
| `macos-chat-mission-publication` | macos | openai-compat | no | same sign-off, reported only (D10) |
| `windows-new-user-zh-planning` | windows | openai-compat | yes | §6 sign-off, `trace-long-use/new-user-zh-planning` (#2055) |
| `macos-new-user-zh-planning` | macos | openai-compat | no | same sign-off, reported only (D10) |
| `windows-education-cross-app-week` | windows | openai-compat | yes | §6 sign-off, `trace-long-use/education-cross-app-week` (#2055) |
| `macos-education-cross-app-week` | macos | openai-compat | no | same sign-off, reported only (D10) |

- **Windows is proved by a person, not a runner.** D10 keeps desktop, installer and upgrade proof
  manual until the Linux cases are green, so v1 has no `windows-native` automated row; a later
  revision adds one with the route #988 already refuses today.
- **macOS never blocks.** The row is collected and reported; a missing, stale or `FAIL` sign-off
  on it never fails the candidate.
- **Linux proof is the `check` and the fake/live soak** already produced by the #988 workflow, so
  the matrix consumes evidence that exists rather than inventing a second runner.
- **The biweekly checklists are bound.** The #2055 biweekly depth checklists — native questions
  and notifications, chat mission publication, the zh first-run planning walkthrough and the
  education cross-app week — each have a required Windows row and an optional macOS row in v1 and
  v2. `core-confidence/desktop-install-and-controls` (install, upgrade, startup, model Save/Test,
  essential controls, hotkeys, app linking, a real response and uninstall/restart) has its
  required Windows row and optional macOS row in v1 and v2.

## Support claims and what proves them

The matrix is also the inventory of what v1 claims and what it deliberately does not (issue scope
item: inventory support claims). A claim with no row is a claim the biweekly does not make, and a
row without evidence is `BLOCKED` or `NOT_RUN`, never assumed:

| Claim | Declared in | Proved in v1 by | State |
| --- | --- | --- | --- |
| Linux: checkout install and `make check` | `README.md`, `scripts/install.sh` | `linux-offline-check` receipt | automated |
| Linux: bounded live soak on one pinned `openai-compat` model | #988 soak lane | `linux-synthetic-soak` receipt | automated |
| Windows desktop: install, startup, app linking, a long trace | `core-confidence/semester-long-trace` | required §6 sign-off (D10) | manual, required |
| macOS desktop: the same checklist | `core-confidence/semester-long-trace` | §6 sign-off | manual, optional |
| Windows/macOS desktop: install, upgrade, startup, model Save/Test, essential controls, hotkeys, app linking, uninstall/restart | `core-confidence/desktop-install-and-controls` | required §6 sign-off (`windows-install-and-controls`) | manual, required |
| Windows desktop: native question windows and notifications | `core-confidence/native-questions-notifications-focus` | required §6 sign-off (#2055) | manual, required |
| Windows desktop: chat mission publication after owner confirmation | `core-confidence/chat-mission-publication` | required §6 sign-off (#2055) | manual, required |
| Windows desktop: a zh first-run planning walkthrough and an education cross-app week | `trace-long-use/new-user-zh-planning`, `trace-long-use/education-cross-app-week` | required §6 sign-offs (#2055) | manual, required |
| Windows native installer, signed `.dmg` | `README.md` (#284) | nothing ships yet | not claimed |
| Native Windows CLI sandboxing | `README.md` (#466) | not available yet | not claimed |
| macOS EventKit calendar/reminders tools | `README.md`, `ppma-eventkit` | no v1 row and no automated proof | not claimed |
| `claude-code`, `codex`, `opencode` providers | `README.md`, `scripts/serve-windows-cli.ps1` | no v1 row; every manual row pins `openai-compat` | not yet in the matrix |
| Upgrades and history import | `scripts/ci_upgrade.py`, `history-import-then-operate` | no v1 row; other lanes cover them | not yet in the matrix |
| `jiuwenswarm` A2A backend (opt-in) | `docs/plans/2026-10-19-jiuwenswarm-a2a-integration.md`, #807 | no v1 row; its live evidence is opt-in and needs a provisioned gateway | not yet in the matrix |
| Native app linking through the real bridge | `linking-native-app` scenario, `README.md` | only the Windows checklist's app-linking step; no automated row | manual only |
| Missions lifecycle, dispatch kinds and delegation | `missions-*` scenarios | no v1 row names a Mission scenario; a receipt's `source_digest` pins whatever the lane ran | not yet in the matrix |
| Fixtures and scenarios behind a row | `tests/scenarios` | receipt `source_digest` (#988), manual `case_hash` (§5.4) | inherited |

Linux runners, headless sessions and shims cannot stand in for a desktop claim, which is why v1 has
no automated Windows row at all: the only Windows proof it accepts is a person's sign-off.

## One synthetic candidate, end to end

`docs/specs/release-matrix-demo/` is a checked-in demonstration, never evidence: synthetic #988
receipts and a synthetic §6 sign-off for one fake SHA (`deadbeef…`), their refusal fixtures, and the
report the command above produces (`report.json`). Its report says `release_allowed: false` and
shows a `PASS` candidate with an absent optional macOS row, which is D10 in one file. It exists
because the issue asks for one synthetic candidate matrix demonstrated with SHA-bound evidence,
redaction and refusal paths before any release gate is enabled.
`tests/ci/test_ci_release_matrix.py::DemonstrationTests` reruns it and fails if the report or the
evidence drifts; that directory's `README.md` has the reproduce command and the refusal table.

## Capability probes

`executor.session` and the route state a **capability**, and a route name is not a machine. The
executor that will carry the receipt therefore records what it can actually prove
(`scripts/ci_capability_probe.py`), and the receipt carries that record under `capabilities`:

| Key | Rule |
| --- | --- |
| `schema` | exactly `ppma-executor-capability-v1` |
| `platform` | `linux`, `macos` or `windows`; it must be the row's platform |
| `session` | `interactive-desktop` only when a desktop is attached and positively confirmed |
| `display` | `true` only for a proven desktop; a probe that fails is `false` |
| `method` | how the session was proved (`x11 session with a live display socket`, …) |
| `probed_at` | when the probe ran, with a zone |

The probe is positively-confirmed or absent: a Linux x11/wayland session whose **display server
socket exists**, a Windows window station with a monitor, or a macOS main display is a desktop;
everything else — an unknown session type, an exported `DISPLAY` with no socket behind it, a failed
probe, an unknown platform — is `headless`. Nothing is inferred from a runner label, an environment
guess or a workflow input, so a runner that merely carries `DISPLAY` cannot claim a desktop (§13
D10). `tests/ci/test_capability_probe.py` fixes each of those answers against a faked environment
and real AF_UNIX sockets, including the Windows and macOS failure paths.

The row's session is a **minimum**, not an equality: a machine with a proven desktop also runs a
headless row, so only a desktop row requires `interactive-desktop`. The matrix refuses a receipt
whose probe is absent, is missing one of the six keys, names another schema or platform, contradicts
its own session and display, fails to prove the desktop a desktop row needs, or carries no method or
timestamp: the row is `BLOCKED` with that reason, never `PASS`. An unknown key in the probe is a
refusal too. `e2e-evidence.yml` writes the probe next to the receipt **before** the routed run and
the producer reads it into memory before starting it, so a candidate's evidence says which session
it was collected in rather than which one it was asked for, and the routed target cannot rewrite it.

## How a row is judged

An automated row is proved only by an accepted #988 receipt that names the **same route and the
exact candidate SHA**, ran on the row's platform, came from the self-hosted executor, carries an
artifact digest, carries a **capability probe that proves the row's session**, and stayed inside the
row's call and time budget. A receipt for another SHA, platform or route is `STALE`; a missing one
is `NOT_RUN`.

A manual row is proved only by a §6 sign-off that names the same case, `case_hash`, candidate
SHA, platform, backend, agent and model, carries a `@tester`, ticks its boxes, names its recording
and is not older than the candidate freeze. A sign-off for another revision is `STALE`; a missing
one is `BLOCKED`, never `NOT_RUN`.

- **The worst evidence wins.** One `PASS` never outvotes a `FAIL`, `BLOCKED` or `STALE` for the
  same row, so a second tester cannot turn a red row green by majority.
- **Evidence is scanned before it is trusted.** A receipt or sign-off carrying something that
  looks like an API key or token is `BLOCKED` and never echoed into the report.
- Optional rows are reported but excluded from the verdict. The candidate verdict is the worst
  status among **required** rows (`PASS` > `NOT_RUN` > `STALE` > `BLOCKED` > `FAIL`), with the
  first blocking row named in the reason.

## How the release gate reads this

`scripts/ci_release_evidence.py` is the reader `scripts/ci_release.py::collected_evidence` calls.
It lists the repository's Actions artifacts, keeps the two kinds a release needs — `#988`'s
`e2e-evidence-*` receipts and the owner's `manual-signoff-<sha>-<platform>` documents — and
authenticates each one by hashing the downloaded bytes against the `digest` the Actions API
reported **and** checking the artifact's Actions run ID against the trusted producer run:
repository/head repository, main branch, head SHA, completed-success status and workflow path.
E2E receipts must come from the trusted `nightly.yml` caller; manual sign-offs must come from
`manual-signoff.yml` dispatched by `Jianyu010`. A matching digest from a PR workflow is not
proof. Anything unauthenticated, unparseable, or bound to another SHA or manifest digest is
dropped. What survives is judged by `evaluate` at the frozen SHA's own manifest. Only required
matrix rows and required manual sign-offs feed `ci_cadence.release_evidence`; optional macOS
failures remain reportable but cannot block a required-row release decision.

The manual sign-off has one producer: `.github/workflows/manual-signoff.yml`, an owner-only
dispatch that writes a redacted document and uploads it as an artifact. A committed YAML file is
not a sign-off — a sign-off has to come back from the Actions API with a digest.

A row's `artifact_sha256` is the digest of the authenticated evidence set that proved it, not one
artifact: `evaluate` judges a row from every document that names it.

## Deliberately not done

- No per-row acceptance fingerprint: a #988 receipt does not carry one, so two rows on the same
  route share a receipt. Splitting them needs a #988 field, not a matrix guess.
- **The matrix module** makes no GitHub read: an absent receipt is `NOT_RUN` even when the lane
  also never ran; it reports what it is handed. The reader above is the only caller that fetches.
- **The matrix module** does not download artifacts; it checks `artifact_digest` for presence and
  shape. The reader authenticates the archive the document arrived in.
- No wiring into `gate.yml`, tags or PR permissions, and no write to a status: `policy.status`
  stays `proposed` until the owner approves a matrix gate (#1283).
- Therefore **Issue #1288 must remain open** until a real cycle produces the rows and the owner
  approves the policy: the reader can only block a release, never authorize one by itself.
