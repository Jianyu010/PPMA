# PPMA #1288 — one synthetic candidate, end to end

This directory is a **demonstration, never evidence**. Everything in it is synthetic: the candidate
SHA `deadbeef…` is not a commit, `@demo-tester` is not a person, no receipt came from a workflow
run, and no tester ran a checklist. It exists so the report-only matrix can be shown end to end —
SHA-bound evidence in, one advisory verdict out, refusal paths included — before anyone enables a
release gate (#1288). Never copy these files into a real candidate's evidence directory, and never
treat `report.json` as a release permission: it says `release_allowed: false`.

## What one green candidate looks like

| Row | Evidence here | Result |
| --- | --- | --- |
| `linux-offline-check` | a synthetic `offline-check` #988 receipt, budget `0` calls / 3600 s | `PASS` |
| `linux-synthetic-soak` | a synthetic `synthetic-soak` receipt, budget `250` calls / 2400 s | `PASS` |
| `windows-semester-trace` | a synthetic §6 sign-off for `core-confidence/semester-long-trace`, signed after the freeze | `PASS` |
| `macos-semester-trace` | **nothing**, on purpose | `BLOCKED`, and the candidate is still `PASS` |

The last row is the point of D10 in one report: an absent macOS sign-off is collected and reported,
never counted. Every receipt and sign-off names the same `deadbeef…` SHA; nothing here could prove a
different candidate, and no two candidates are mixed.

## Reproduce

```sh
python3 scripts/ci_release_matrix.py --manifest docs/specs/release-matrix-v1.json \
    --candidate deadbeefdeadbeefdeadbeefdeadbeefdeadbeef \
    --receipts docs/specs/release-matrix-demo/receipts \
    --signoffs docs/specs/release-matrix-demo/signoffs \
    --frozen-at 2026-11-02T00:00:00Z \
    --out docs/specs/release-matrix-demo/report.json
```

The command prints `PASS: every required row is PASS on this candidate (report-only; no release is
authorized)` and exits 0. `report.json` is that output as checked in;
`tests/ci/test_ci_release_matrix.py` reruns the command and fails if the file and a fresh run
disagree, so the demonstration cannot drift from the code it demonstrates. The demo receipts carry
the same key set as `scripts/ci_e2e_evidence.py::_write_receipt`, including the synthetic executor
capability probe (`headless`, as the Linux rows are), and their `artifact_digest` and
`check_digest` recompute from `artifact_files` and `assertions` the #988 way; the sign-off passes
`tests/scenarios/manual.py::load_signoff`, so it is a real §6 sign-off in shape and only synthetic
in content.

## Refusal paths

Each fixture in `refusals/` is dropped into a copy of this directory, and the same command then
produces a red candidate:

| Fixture | Injected as | Candidate | Rule it exercises |
| --- | --- | --- | --- |
| `receipt-another-sha.json` | the soak receipt | `STALE` | evidence names another candidate SHA |
| `receipt-without-probe.json` | the offline receipt | `BLOCKED` | an executor capability probe is missing (#1288) |
| `signoff-before-freeze.yaml` | the Windows sign-off | `STALE` | the sign-off predates the candidate freeze |
| `signoff-without-tester.yaml` | the Windows sign-off | `BLOCKED` | a sign-off with no tester proves nothing |
| `signoff-with-credential.yaml` | the Windows sign-off | `BLOCKED` | a credential blocks the row and is never echoed |
| `manifest-no-windows-row.json` | the manifest | `BLOCKED` | §13 D10 needs a required Windows row |
| `manifest-linux-route-for-windows.json` | the manifest | `BLOCKED` | a Linux route cannot prove a Windows row |

`tests/ci/test_ci_release_matrix.py::DemonstrationTests` runs all seven end to end and asserts the
candidate verdict, the row that went red, the reason a reader audits, and that the credential value
appears nowhere in the report. A red required row is the candidate — one `PASS` never outvotes it.
