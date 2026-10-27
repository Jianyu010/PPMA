# PPMA #1288 — report-only release matrix v1

`docs/specs/release-matrix-v1.json`, `scripts/ci_release_matrix.py` and
`tests/ci/test_ci_release_matrix.py` are an **offline, report-only** foundation for the biweekly
release matrix, not an installed release workflow. The module makes no network or model call,
reads no GitHub token, writes no ref, opens no PR and changes no status: every report says
`release_allowed: false`, and the policy in the manifest is marked `proposed`.

## Run

```sh
python3 scripts/ci_release_matrix.py --manifest docs/specs/release-matrix-v1.json \
    --candidate <40-hex-sha> [--receipts DIR] [--signoffs DIR] [--frozen-at ISO] [--out PATH]
python3 -m pytest -q tests/ci/test_ci_release_matrix.py
```

`--receipts` reads `*.json` #988 receipts and `--signoffs` reads `*.yaml` spec §6 sign-offs, both
at any depth below the named directory, because §7.3 nests them under scenario and case. The
exit code is always 0: the verdict lives in the JSON body and in the final
`<STATE>: <reason> (report-only; no release is authorized)` line. Nothing reads this report yet,
and no exit code, artifact or status is a release permission.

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

- **Windows is proved by a person, not a runner.** D10 keeps desktop, installer and upgrade proof
  manual until the Linux cases are green, so v1 has no `windows-native` automated row; a later
  revision adds one with the route #988 already refuses today.
- **macOS never blocks.** The row is collected and reported; a missing, stale or `FAIL` sign-off
  on it never fails the candidate.
- **Linux proof is the `check` and the fake/live soak** already produced by the #988 workflow, so
  the matrix consumes evidence that exists rather than inventing a second runner.

## How a row is judged

An automated row is proved only by an accepted #988 receipt that names the **same route and the
exact candidate SHA**, ran on the row's platform, came from the self-hosted executor, carries an
artifact digest, and stayed inside the row's call and time budget. A receipt for another SHA,
platform or route is `STALE`; a missing one is `NOT_RUN`.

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

## Deliberately not done

- No per-row acceptance fingerprint: a #988 receipt does not carry one, so two rows on the same
  route share a receipt. Splitting them needs a #988 field, not a matrix guess.
- No GitHub read: an absent receipt is `NOT_RUN` even when the lane also never ran; the matrix
  reports what it was handed.
- No artifact download or re-hash; `artifact_digest` is checked for presence and shape only.
- No wiring into `gate.yml`, `ci_release.py`, tags or PR permissions, and no write to a status:
  `policy.status` stays `proposed` until the owner approves a matrix gate (#1283).
- Therefore **Issue #1288 must remain open** after this prototype.
