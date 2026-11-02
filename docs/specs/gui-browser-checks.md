# Browser GUI checks — report-only foundation (#1293)

The browser-driver foundation merged in PR #1417. The Linux fake scenario-worker
entrypoint is executable and, since 2026-10-27, has a trusted SHA-bound run on the
CN tier-1 pool (see "First CN-pool execution"); there is still **no cadence PASS**
(weekly, biweekly or Nightly) and no live-engine nightly main-path coverage yet.
It complements the canonical `docs/specs/regression-scenarios.md` and the #1285 reservoir.

## Scenario-worker adapter (Linux fake only)

`tests.scenarios.runner` admits `--backend fake` only with `--agent fake`,
`--model fake` and `--platform linux`. Unlike `any`, the `fake` label matches
only explicit `backends: [fake]` cases. The two weekly GUI seeds now have
`implementation: automated` and the reviewed entrypoint
`tests/scenarios/gui_entrypoint.py::run_case`. This executes *both* English
and 简体中文 against separately spawned disposable fake PPMA instances; no
existing server or model provider is used. The worker requires actual complete
case/ledger identity from the browser driver, and rejects missing language,
wrong case digest, false ledger cursor, or route/action failures. Results and
`failure.png` are retained under the scenario receipt's
`cases/gui-controls/<case-id>/<language>/` directory.

Invoke it with `--backend fake --agent fake --agent-model fake --max-calls 0`.
The parent worker strips model API keys on the fake row and still bounds the
subprocess by the case's minute cap. The worker also replaces `HOME` with a
private temporary directory: Playwright's default browser cache under the
runner's HOME is therefore invisible. The trusted manual workflow sets
`PLAYWRIGHT_BROWSERS_PATH` to one lane-private directory for Chromium
installation, the standalone browser reports, and the canonical scenario
worker; only this non-secret browser-cache path is forwarded to the worker.
That directory is one pool-wide path for the six `ppma-ci-cn-check` runners,
`$HOME/.cache/pw-browsers` on the runner user, written to `$GITHUB_ENV` before
the install because `$HOME` is not an allowed expression context. It is not
`runner.temp`, which is wiped between jobs, and not `runner.tool_cache`, which
is per runner *instance*: that made each of the six fetch the 164.7 MiB
Chromium separately — dispatch `40836336487` downloaded 122 MiB into
`actions-runner-03/_work/_tool` and its 15-minute cap killed it at 74%.
Sharing this directory is safe where sharing uv's cache was not: playwright
holds its own `__dirlock` around an install and `concurrency:
gui-controls-report` serialises the lane, so no lock makes one lane wait on
another. On 2026-10-29 the pool directory already held Chromium build v1200 —
the build `playwright 1.57.0` pins — with `INSTALLATION_COMPLETE`, laid down on
2026-10-27 and verified launching a page on that host, so a warm directory makes
the browser step a no-op (#1921).
A missing or mismatched Chromium remains a failure, never a skip. Its `OBSERVED_PASS` is a local
**report-only execution observation**, not a weekly/release credential.
Default PR `make check` runs offline negative tests only (no Chromium install).
The main-only manual `gui-report.yml` also invokes
the canonical fake scenario worker and verifies both case/language result files,
zero observed model calls and the exact Actions SHA. Since 2026-10-27 it runs on
the CN tier-1 pool and has produced a successful SHA-bound artifact ("First
CN-pool execution" below), so the lane is evidence-producing; what that run is
not is cadence evidence (see above).
The fake GUI cases require SHA-bound evidence from that trusted, main-only
browser lane (ADR-0021 Amendment 17); the live configure → Test → request →
feed-answer path needs a *model-bearing* trusted runner instead, since the CN
host of that browser lane holds no model credential (Amendment 11 point 2) and
the browser jobs run `--profile fake --agent fake` at zero model calls. Owner D7
also requires an independent, bounded fake Nightly observation; scheduling alone
is not execution evidence.
A missing Chromium, a run outside the admitted main-only lane, missing
screenshot/ledger or broken route is a failure, not a skip or implied success.

## Execution contract

The `--spawn-fake` launcher owns an isolated `ppma serve --profile fake --agent fake --auth dev`
process on `127.0.0.1:<random-port>` with a private HOME and stripped model credentials.
It boots that server with `gui_seed.SEED_SCRIPT` (the same fake-agent seed the scenario
worker passes), so a case that answers a feed question runs from this command too (#1293).
The fake profile is in-memory; no persistent data directory is used. The browser
runner must never connect to an existing personal instance. Browser automation is
report-only until #1283's owner-approved policy, and it does not modify `merge-gate`.
On POSIX, teardown signals the launched process group with SIGTERM and,
before reaping the session leader, SIGKILLs remaining descendants; the unreaped
leader keeps the PGID reserved against reuse. If an earlier readiness poll
already reaped the leader, teardown deliberately does not signal that PGID,
which might now belong to another process. This conservative fallback may
leave orphaned descendants and must be accounted for in runner isolation;
it is not a substitute for complete process lifecycle E2E. On the Linux runner,
readiness now additionally checks that the spawned child's own /proc/<pid>/fd
contains the inode of the 127.0.0.1 listening socket in /proc/net/tcp for the
selected port. A different local server returning valid ledger-shaped JSON
is rejected. The /proc/net/tcp parser skips empty/short/malformed records,
compares loopback addresses using the host's byte order (including big-endian
Linux), and still requires the exact IPv4 127.0.0.1 bind that --host requests:
wildcard and IPv6 sockets are not accepted as proof. The identity result
separates owned (True), unowned (False), and unverifiable (None); any
unverifiable or foreign listener is fail-closed, never PASS. On unsupported
non-Linux hosts the isolated launcher fails explicitly before starting a
server; on Linux with unreadable /proc or its child fd symlinks it reports
an explicit verification error rather than falsely accusing an unrelated
listener. A readable but unrelated fd is sufficient for a confirmed mismatch
only if no fd could be hidden by a readlink error. An empty or vanished child
fd directory also remains unverifiable, never a PASS. Offline negatives cover
endian conversion, malformed lines, wrong PID/inode, denied/partly denied
readlink, child-exit races, missing /proc and non-Linux startup. This
proves the listener identity at readiness, not absence of later process
exit or all orphaned descendants. If process-group SIGTERM fails (for example ESRCH after the child moves to another group), teardown attempts `Popen.kill()` on the **owned child only** and waits for it; it must never escalate against an unverified PGID. Permission errors and bounded reap timeouts do not replace the original GUI error, but a failed child kill is not proof that the child exited. Offline regression tests cover both ESRCH and PermissionError. Cleanup errors must not overwrite the original browser failure.

`gui:` supports only `action: click|fill|select|check|expect`, `role`, and a **complete
accessible name**. `fill` additionally needs `value` and a `textbox` or `spinbutton` role (a
number input with bounds is still filled with text); `select` needs the option's visible label
as `value` and a `combobox` role; `check` needs a `checkbox` or `radio` and takes no value.
`name` — and a `select`'s `value` — may be a
single string or `{en: ..., zh: ...}` for language-specific text. The allowed roles are
`button`, `menuitem`, `textbox`, `heading`, `dialog`, `checkbox`, `radio`, `combobox`,
`slider`, `spinbutton`, `link` and `status`. Arbitrary selectors and scripts are
forbidden. The canonical #1285 reservoir validator rejects malformed
steps before execution; its integration tests run without Playwright. Every actual browser case runs separately with English
and Simplified Chinese. A missing translation is a failure, not a fallback PASS.

The executor restricts browser traffic to the one explicit HTTP IPv4 loopback
origin and disables service workers and WebSockets. The owner-only ledger and settle
assertions use a direct `http.client.HTTPConnection` to `127.0.0.1`, **not**
Playwright `page.request` (which bypasses `context.route`), so proxy settings,
redirects, off-origin hosts and oversized/malformed JSON cannot silently pass.
It captures a pre-action `/_local/ledger` head cursor and checks only events
committed **after** that cursor. No previous run may satisfy a new predicate.
The settled barrier has a 30-second timeout. Afterward, the driver verifies
that **each** returned ledger row has a strictly increasing cursor greater
than the pre-action baseline and no greater than the server head; an ignored
`after` parameter or a restarted server therefore fails closed. Failed cases save `result.json`
and, when a page exists, `failure.png` under the case results directory.

The settings walk also reads saved state back (#1293). A `local` predicate names one key of
`shapes.LOCAL_ROUTES` — `timezone` (`/_local/timezone`), `proactivity`
(`/_local/proactivity`) or `interruptions` (`/_local/interruptions`) — plus a dotted path into
that one document, so a case can read those three owner routes and nothing else. The driver
polls the route to a deadline, because a preset click's `PUT` is still in flight when the step
returns, and an unmet read is its own structured
`failure` (`{"kind": "local", "predicate": …, "found": …}`), never a banner's word. Ledger
predicates stay separate and are declared first: the broken-route negative still proves its
`>=N` shortfall.

The standalone CLI uses the canonical strict YAML loader and `Case` schema
validator. Duplicate YAML keys, unknown fields, malformed steps and missing
required predicates fail before the fake backend launches. Valid click/expect
steps retain their input shape after validation (no synthesized `value: null`);
an offline CLI regression verifies this without launching a browser. Startup
failures remove stale screenshots. Oversized readiness responses fail immediately,
without retrying until the startup deadline. Non-POSIX teardown also tolerates
races where `terminate()`, `kill()` or the final reap raises, so cleanup cannot
replace the original browser error. A failed signal is not evidence of successful
cleanup; the isolated runner still needs real process-lifecycle E2E.

## Dependency and runner provisioning still required

Playwright is pinned in the **optional test-only uv dependency group** `gui`
(`pyproject.toml`, resolved in `uv.lock`); install it with
`uv sync --locked --group gui` and provision matching Chromium on the Linux
browser runner — the CN tier-1 pool since 2026-10-27 ("Runner platform" below).
Never add the group or a browser download to default PR CI:
PR `make check` installs the default and `dev` groups only, and the driver's
lazy runtime import keeps it browser-free. Installing the `gui` group and
Chromium is confined to the two non-PR browser jobs: the manual
`gui-report.yml` dispatch and its D7 Nightly `gui-fake` caller, which both run
the same reusable workflow steps. A missing browser causes a FAIL artifact in
the GUI runner, not an implicit skip or green status.

When provisioned, the report-only invocation is:

```sh
python -m tests.scenarios.gui_browser \
  --spawn-fake \
  --case tests/scenarios/gui-controls/cases/web-request-box/case.yaml \
  --out .ppma/gui-results/web-request-box/en --language en
```

Repeat for `--language zh` and a distinct results directory. `--spawn-fake`
allocates an ephemeral loopback port, waits for owner-only ledger readiness
using a direct no-proxy/no-redirect socket, and terminates the process on every outcome.
Because a case may answer a feed question, the disposable backend boots with
`gui_seed.SEED_SCRIPT` (the same fake-agent seed the scenario worker passes), so this
invocation runs the checked-in cases unchanged; `--base-url` remains for an externally
provisioned isolated fake instance, never a personal PPMA instance.
Do not publish artifacts containing owner tokens, keys or personal data.

## Report-only bilingual request-box E2E and broken-route negative

The additive `python -m tests.scenarios.gui_report --out .ppma/gui-results/request-box`
invocation runs the checked-in `web-request-box/case.yaml` against **four
separate disposable fake PPMA servers**: normal EN and ZH runs, then EN and ZH
runs where Playwright aborts the exact `/_local/requests` GUI submission
route. The request-box click still runs through its accessible name, and the
ledger assertion must fail after that deliberate route fault. A fault-injected
FAIL is **only** a successful negative proof if an intercepted request was
counted, the result carries the structured `failure` predicate the driver read
from the strictly validated selected case, that predicate is also listed in the
run's recorded `case_ledger` set, its recorded `found` count is below the
predicate's declared `>=N` bound, the rendered error names that exact predicate
and count, and the exit code was nonzero. Free text that merely mentions the
ledger, a crash or settle failure after the interception, a predicate borrowed
from another case, and a satisfied predicate all leave the check unverified. A
browser crash, missing language, missing Chromium, missing/stale `result.json`,
wrong endpoint or arbitrary FAIL cannot satisfy the negative proof.

Each run writes its own `result.json` (and a screenshot where a page exists);
the bilingual launcher emits `report.json` summarizing four evidence checks.
Its stdout contains **only** one report JSON document (inner driver JSON is
suppressed); invalid/duplicate-key scenario YAML fails before any backend
launch. The aggregate `report.json` is deleted before the new attempt and
replaced atomically only after all four runs have finished. A SIGINT/timeout
or unhandled exception leaves no stale prior PASS report to upload; offline
negatives verify cancellation and atomic publication. If the deny-route post-processing changes PASS to FAIL, it captures
`failure.png` while the browser page is still open, rather than after
Chromium is closed. The result is always marked `report_only: true` and `release_evidence: false`,
even if all four checks pass. The launcher removes earlier result artifacts
before running, and `--deny-request-route` is rejected for `--base-url`
to avoid altering a user-provided instance. The browser route fault blocks
only `/_local/requests` on the isolated origin; direct owner-only ledger reads
remain bounded and cannot follow redirects.

This entrypoint had no green real browser run when this section was written;
run 40377307929 on `main` at `4604498b` now supplies one — both cases positive in
`en`/`zh` with their broken-route runs failing as designed, an exact SHA and a
verified runner ("First CN-pool execution"). Provision Playwright and matching
Chromium exclusively on the Linux GUI execution machine.
Do not add a browser download to default PR `make check` or treat synthetic
unit-test stubs as actual GUI proof. A green entrypoint is still only a
report-only fake observation: it promotes no probation case, and it is neither
cadence nor release evidence.

## Dual-case route-fault and manifest binding (#1511)

Both checked-in GUI seeds intentionally finish with a bilingual request-box
`fill` and `click` followed by `wait: settled` and a `user.request >=1`
ledger predicate. Consequently the `/_local/requests` fault is exercised by
**both** seeds, including `settings-controls` after its settings walk. An
offline manifest contract test rejects removal or renaming of that final
request sequence; if a future case does not submit a request, it needs its
own declared negative rather than borrowing this route-fault protocol.

The manual report validator strictly parses the expected case YAML and
compares its normalized SHA-256 digest and ledger predicates with **each**
browser driver's `result.json`, not just the report wrapper's `case` path.
The digest is calculated from the schema-validated mapping actually executed
by the browser driver. This catches accidental cross-case result substitution
and mismatched artifacts, including a copied report with its path relabeled;
it is a consistency check, **not** a signed provenance attestation against an
attacker able to rewrite the whole artifact. Evidence remains report-only and
must be obtained from the trusted, exact-SHA Linux runner before promotion.

## Coverage and remaining work

Two seeds declare the planned split from #1293: `web-request-box` currently at
`tier: weekly` (the nightly main-path request box **target**, not yet counted)
and `settings-controls` at `tier: weekly` (the
Settings menu, General, Privacy, Backup and export, Apps and model pages, each
asserted by its exact bilingual accessible name). The settings walk also opens
Import, Proactivity, Timezone, Language and About, and reads their value
controls: the category `combobox` is changed by `select`, the language `radio` is
set by `check`; the proactivity dial is read back from `/_local/proactivity`, the
quiet-hour `textbox`es and the interruption `spinbutton` are written and then read
back from `/_local/interruptions`, and the export/backup buttons are asserted by
name. Both are
already `implementation: automated` in their manifests (§"Scenario-worker adapter"
above); what is still pending is their **probation** status, which only #1283's
owner policy lifts. The scenario runner has now executed both `gui` cases on the
trusted lane, in English and 简体中文, against real Chromium and an isolated fake
server. The positive and the broken-route negative both come from the SHA-bound
CN-pool artifact of run 40377307929 ("First CN-pool execution"), which supersedes
the earlier **local WSL `gui_report`** observation; nothing here depends on the
`ppma-gate` job-started hook, which still exists and is still tested for the jobs
that remain on that host.

Not yet expressible, so deliberately unseeded rather than faked: the model
page's **Test connection** control is only asserted to render, because a real
test needs an engine route and a saved `Backend`; the engine-trust rows,
`Sessions`, the clearance grid and holding choices need linked apps or a
connected engine that the fake profile does not create. A feed question is no
longer on that list (#1293): the isolated fake backend boots with a fixed
fake-agent script (`serve --fake-script`; `gui_seed.SEED_SCRIPT`), whose
first decision asks one `ui.ask` about the request the case submits, and the
ledger predicate matches an answer's `outcome` row by its `command_type` — the
nightly `web-request-box` case clicks the seeded option and proves the recorded
answer that way. The live-engine main path (all four steps end to end) belongs
to the nightly row once those exist.
Do not treat either seed as full main-path coverage. The `gui-controls` scenario
keeps `floor: weekly` until #1283's owner policy is approved; `implementation:
automated` does not waive §9 verdicts, and a probation case cannot be counted as
nightly PASS.
Promote the case tier and floor to nightly together, with fail-closed runner
negatives, only after actual execution evidence. Electron and native
question windows remain manual under #1288. The full CI (`make check`) and
Gate Queue must pass before closing #1293.
PR #1417 passed CI, hygiene, OpenCode Review and `merge-gate` before its
automatic merge; that is evidence for the foundation only, not GUI E2E.

## Evidence level (2026-10-25)

Thirteen focused offline unit tests pass (including no-proxy, HTTP 302 and malformed/oversized
owner-response negatives), and system Chromium can execute exact-name
Playwright click/fill on an in-memory synthetic HTML page. This proves only
the browser interaction primitive, **not** PPMA's actual `/app/` integration.
An attempted localhost HTTP GUI run was rejected by this sandboxed browser
(`ERR_BLOCKED_BY_ADMINISTRATOR`); it does not establish a product failure.
The dedicated Linux E2E on the trusted lane and its deliberate broken-route
negative remain mandatory for promotion to `automated` and for closing #1293;
both now exist for the fake lane ("First CN-pool execution"), and the promotion
itself is the owner's decision.
The F5/F8/F9/F10 follow-up was merged as PR #1435 after exact-head
`make check`, Hygiene, OpenCode Review and Gate Queue passed. That merge
does not prove real browser E2E or permit closing #1293.

## Linux browser report workflow: manual and D7 Nightly (2026-10-26)

`.github/workflows/gui-report.yml` supports a strict `workflow_dispatch` on
`main` and a reusable `workflow_call` from `nightly.yml`'s `gui-fake` job.
The Nightly caller runs only for a real scheduled or timer-triggered night,
after the duplicate-night guard, on `main`, and asks for an advisory outcome
with `with: soft_fail: true`.

A hard-failing `admission` job alone decides whether the evidence job is
advisory, and only then does the `report` job take
`continue-on-error: ${{ needs.admission.outputs.advisory == 'true' }}`. Two
tempting shortcuts are refused by construction: the dispatch input never drives
tolerance (a hand run could otherwise make its own failure a pass), and the
inherited event name is never inspected (a reusable workflow sees its caller's
event, so a hand-dispatched Nightly would look hand-dispatched). The admission
checks `GITHUB_REPOSITORY == Jianyu010/PPMA` and compares `github.workflow_ref`
against the **fully qualified** `Jianyu010/PPMA/.github/workflows/gui-report.yml@refs/heads/main`
or `Jianyu010/PPMA/.github/workflows/nightly.yml@refs/heads/main`.
A matching filename in another repository or a tag/feature-ref caller is rejected,
even if it requests `soft_fail: true`. A direct main GUI dispatch is always strict;
only the trusted main Nightly caller can request an advisory outcome. `continue-on-error` is not a legal keyword on a `uses:` job,
which is why the tolerance lives in the callee rather than on the Nightly job
that calls it.

Both paths fetch the exact `GITHUB_SHA` tree via the GitHub API on the CN
tier-1 self-hosted pool (see "Runner platform" below) and install the locked
optional `gui` dependency group (Playwright `1.57.0`) and matching Chromium
**only in this workflow**. `UV_CACHE_DIR` is one lane-private directory for the
pool (`$HOME/.cache/ppma-gui-uv` on the runner user), written to `$GITHUB_ENV`
by a step before the install because `$HOME` is not an allowed expression
context and job-level `env` may not use the `runner` context (doing so makes
GitHub reject the workflow file with no job at all). It is not under
`runner.temp`, which is wiped between jobs, and it is not per runner either: the
six `ppma-ci-cn-check` runners are one host and one user. It is also not uv's
default `$HOME/.cache/uv`, which the pool does share, because uv locks a cache
it writes to: one shared directory would let another lane's download fail this
install after `UV_LOCK_TIMEOUT`, and let a 75-minute GUI fetch stall the night's
check, soak and live jobs on their own lock timeout.

The private directory is filled from the pool's warm cache by hardlink —
`archive-v0`, `wheels-v7`, `interpreter-v4`, `simple-v27` and `builds-v0`, but not
the `sdists-v10` source archives the `gui` group never builds from — so it never
starts empty. The step tops up on every run (`cp -aln`), not only into an empty
directory: a cancelled install leaves a partial cache, and an "only if empty"
guard would read that as already seeded and never fill the gap. `-n` links only
what the lane lacks, so a warm run costs a walk of 121k entries (~7 s on the
host) and picks up whatever the pool fetched since, including new pins. No wheel
bytes are copied and both caches share one copy of them;
uv's relative `wheels-v7` links resolve inside the copy (checked on the host), and
the 121k entries cost ~134 MB of directory metadata once. Both earlier choices
started empty:
`runner.tool_cache` made the lane fetch the whole lock six times, once per
runner, and #1978/#1984 introduced the private directory without seeding it, so
on 2026-10-29 dispatch `40816388356` spent its entire 75-minute install cap over
a link measured at ~29 KB/s to `files.pythonhosted.org` and still had not
fetched the 43.8 MiB playwright wheel, while `$HOME/.cache/uv` already held
`playwright/1.57.0-py3-none-manylinux1_x86_64` from 2026-10-27.
`UV_LOCK_TIMEOUT` is 120 seconds, so a lock left by a step killed at its cap
fails the next step in two minutes instead of holding it for five. The 75-minute sync and 15-minute browser step caps remain
fail-closed bounds, not proof that Chromium is provisioned: at 29 KB/s a cold
~90 MB lock needs ~53 minutes, which is why 15 (dispatch `40806366483`) and then
30 (`40810200310`) both fired mid-download.
The canonical `tests.scenarios` run starts only when
both the install and the browser step succeeded: otherwise every case fails at
`BrowserType.launch` and the receipt reports the GUI controls as broken when the
cause is a missing browser (#1921). A failed install or browser step also writes
`.ppma/gui-results/not-run.json` — the SHA and which step failed (`tree`, `install` or `browser`,
with all three outcomes when none failed outright) — because the
upload keeps `if-no-files-found: error`: without it a lane that never reached a GUI case
publishes no artifact at all, and the red run cannot be told apart from a broken GUI (#1921).
On that blocked path the case, validator and verifier steps are gated on the install and the
browser as well, and the validators are bounded at 5 minutes: run `40803266790` showed the
validators re-downloading the dev group over the link that had just failed (five minutes), then
failing the verifier on a lock the killed sync left behind. Every `uv` step also sets
`UV_HTTP_TIMEOUT` to 120 seconds, because uv's 30-second default failed a 1.2 MB wheel
(`distlib`) after four retries on the CN link and took the whole sync with it.
The job has a **180-minute** outer cap, including headroom for evidence upload
and the summary. It executes `web-request-box` and `settings-controls`
separately, each with isolated English/简体中文 normal and deliberately broken
route runs (eight disposable fake servers in total). It also invokes the
canonical `tests.scenarios` fake worker with `--max-calls 0`, validating
both languages, case identities, zero model calls and the exact Actions SHA.
A failure in one case does not prevent collecting the other's report.

The `.ppma/gui-results/<case>/report.json` validators reject a substituted
case, ledger predicate or SHA, including under `python -O`. Missing uploads,
Chromium, runner admission, actual clicks, route intercepts or ledger evidence
are **BLOCKED/FAIL**, never synthetic PASS. Artifacts and failure screenshots
are retained seven days. A successful browser observation is only
`OBSERVED_PASS`, not trusted live-model, weekly or release proof.

The fake Nightly observation is advisory and independent of the live-model
budget. `gui-fake` is excluded from Nightly `check`, `report` and `tag`
release-proof dependencies. Neither browser dependencies nor real-model calls
enter PR `make check`, and this workflow does not change `merge-gate`.

For a strict manual run, select **GUI controls browser report** in Actions,
choose `main`, and dispatch. The dispatch trigger declares `soft_fail` only so
the input always resolves — a job-level expression over an input a dispatch
trigger does not declare made GitHub reject every dispatch at creation with no
job at all. Its value is ignored for a dispatch, so the run's conclusion is the
real one. Inspect the run's
`gui-report-<sha>-<run-attempt>-<run-id>` artifact: the two case reports,
per-language `result.json` files and failure screenshots. Verify the exact
SHA, `status`, `verified`, denied-route counts and canonical zero-call
receipts. The artifact name is attempt-unique but deliberately ends in
`<run-id>` to avoid Nightly's findings pattern `*-<run-id>-*`.

**Runner admission:** The workflow's own `admission` job is the guard that
keeps this lane on `main`: it fails any ref other than `refs/heads/main` and
any caller that is not one of the two files above, so a PR-sourced event never
reaches a browser step. The `ppma-gate` host additionally carried an
`ACTIONS_RUNNER_HOOK_JOB_STARTED` allowlist admitting exactly
`gui-report.yml@refs/heads/main`; the repository's `tools/ci/gate-job-started`
still contains the entry and `tests/ci/test_gate_hook_allowlist.py` still
checks it, but since 2026-10-27 this lane no longer runs on that host (see
"Runner platform"), so that hook no longer decides anything for it.

**First trusted execution (2026-10-26):** the D7 Nightly run `40316116551` on
`main` at `00964501` reached the browser step for the first time and was
**blocked by the runner's platform**, not by the product: the locked Playwright
`1.57.0` publishes no Chromium for `ubuntu26.04-x64`
(`ERROR: Playwright does not support chromium on ubuntu26.04-x64`), so
`playwright install chromium` exits 1 and every later step reports
`BLOCKED`/`FAIL`. Its artifact
`gui-report-0096450104e84d0f5153a38e3afc3679f7fc3b40-1-40316116551` records that
outcome and is **not** evidence of a working GUI. Provisioning must choose one
of: a Playwright release that supports the runner's distribution, a
host-provisioned Chromium passed through `PPMA_GUI_CHROMIUM`, or a browser job
on a supported image. The third option was taken; see "Runner platform" below.
The same night showed the shared uv cache making
`uv sync --group gui` take ~55 minutes; this follow-up isolates that cache per
run attempt and retains a bounded install step.

The first two manual dispatches of this workflow also failed at creation with
**no job at all**: a job-level `continue-on-error` reading an input the
`workflow_dispatch` trigger did not declare made GitHub reject the run before it
had a job. Declaring the input restored job creation, but that also handed a
dispatch the switch for its own tolerance. The final shape keeps the
declaration (so the input always resolves) but moves the decision to the
`admission` job, whose verdict a dispatch cannot influence. Verified on a
non-main ref: a dispatch now has jobs and fails at the main-only guard as
intended.

**Runner platform (2026-10-27):** the lane now runs on the CN tier-1 pool
(`runs-on: [self-hosted, ppma-ci-cn-check]`) for both `admission` and
`report`, because neither previous platform could run the pinned browser:

- `ppma-gate` (hp-laptop, Ubuntu 26.04) publishes no Chromium for
  `ubuntu26.04-x64`, and its `-1`/`-2` runners additionally fail at
  `Set up runner` before any step (the 2026-10-26 validation dispatch
  `40367573273` reached no script at all);
- GitHub-hosted `ubuntu-24.04` minutes are billing-blocked (#342, #1545).

The CN host is Huawei Cloud EulerOS 3.0. Playwright 1.57.0 does not refuse
that distribution — it falls back to its generic `chromium-linux.zip` — but
that image ships without the browser's shared libraries and has no `apt`, so
`--with-deps` cannot run. The host therefore carries them, installed once as
root:

```bash
dnf -y install alsa-lib atk at-spi2-atk at-spi2-core cairo cups-libs \
  mesa-libgbm nspr nss nss-util pango \
  libXcomposite libXdamage libXext libXfixes libXrandr
```

Verified on 2026-10-27: the downloaded Chromium starts headlessly both as
root and as the `ppma-ci` runner user (`title: ppma-probe`), and the download
itself is ~172 MB — a ~1 MB/s burst over a ~130 KB/s sustained rate — so the
provisioning step is bounded at 15 minutes, and the browser is kept in one
pool-wide directory so every runner on the host, and every later night, skips
the download. A host without these packages fails at browser launch inside the
case run, not at provisioning.

**First CN-pool execution (2026-10-27):** dispatch
[40377307929](https://github.com/Jianyu010/PPMA/actions/runs/40377307929) on `main` at
`4604498b4bcc77a67da107f085f375e4d39c9878` — the merge commit of #1579 — completed
**success**. `admission` ran on `ppma-ci-cn-check-06` and `report` on
`ppma-ci-cn-check-05`; every step passed, including the Chromium provision, both
case executions and the exact-SHA validators. Its artifact
`gui-report-4604498b…-1-40377307929` records `report_only: true`, that head SHA,
and `verified: true` on all eight rows: `web-request-box` and `settings-controls`
each PASS in `en`/`zh` normal with their `en`/`zh` broken-route runs in the
expected FAIL state. The canonical `tests.scenarios` run reports 10/10
`OBSERVED_PASS` at `observed_calls_used: 0`. This is a working fake-model browser
observation on the runner platform above; it is not release evidence.

**Remaining acceptance:** The D7 scheduled fake Nightly wiring is code, not a
successful Nightly run, and the CN-pool evidence above came from a strict
dispatch, not from a Nightly. Do not promote the probation GUI cases on the
strength of PR CI or synthetic `OBSERVED_PASS`. The live engine configure → Test
→ request → feed-answer nightly main path, weekly all-controls state/effect
assertions and Electron/native manual acceptance (#1288) remain outstanding.
