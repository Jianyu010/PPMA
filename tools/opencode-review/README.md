# OpenCode PR review on hp-laptop

Source of truth: `tools/opencode-review/` in Jianyu010/PPMA (since #394). The runner executes
the deployed copy in `~/opencode-review` on hp-laptop, never code from a PR; deploy with step 2
of "Setup from scratch" after a change merges.

GitHub PR events dispatch a job to a self-hosted Actions runner on **hp-laptop**
(company network). The runner asks a tool-less OpenCode agent, backed by the company
LLM gateway, to review the PR, then posts the result as a native PR review with
inline comments. Neither the Mac nor the pgyclient tunnel is involved after setup:
hp-laptop connects out to GitHub over HTTPS on its own Wi-Fi.

```
PR opened / pushed ──► GitHub Actions ──(runner long-poll, outbound HTTPS)──► hp-laptop
                                                                              │
   bwrap sandbox: runner ─► review-pr ─► opencode (no tools) ─► 127.0.0.1:18081 csi-relay ─► LLM gateway
                                │                                   (adds API key, outside sandbox)
                                └─► GitHub REST API: diff, file contents, POST review (GITHUB_TOKEN)
```

## Layout

| Path (repo) | Deployed to (hp-laptop) | What |
|---|---|---|
| `.github/workflows/opencode-review.yml` (PPMA) | `.github/workflows/` of each target repo | the workflow |
| `bin/review-pr` | `~/opencode-review/bin/` | fetch diff, run OpenCode, validate, publish |
| `config/opencode.json` | `~/opencode-review/config/` | reviewer agent: relay provider, all tools denied |
| `prompts/reviewer.md` | `~/opencode-review/prompts/` | the review prompt and JSON output contract |
| `runner/runner-sandbox` | `~/opencode-review/runner/` | bwrap jail for the runner and all its jobs |
| `runner/runner-ctl` | `~/opencode-review/runner/` | supervisor, cron entry points, status, logs |
| `runner/install-runner` | `~/opencode-review/runner/` | download (sha256-checked) and register a runner |
| `slots/` | `~/opencode-review/slots/` | empty lock files `1`…`20`, one per gateway slot (#927, #1132) |
| `tests/` | | unit tests for diff parsing, validation, sanitizing |
| (npm) | `~/opencode-review/opencode/` | pinned `opencode-ai@1.18.32` (the box's snap opencode cannot run in bwrap) |
| | `~/gh-runner/<instance>/` | one runner per repo (`gpu-daemon`, `ppma`) |
| | `~/gh-runner/state/<instance>/home/` | the sandbox's `$HOME` (opencode cache and sessions) |
| | `~/gh-runner/logs/` | `<instance>.log` (runner stdout), `runner-ctl.log` |

## How a review runs

1. Trigger: `pull_request_target` (opened, synchronize, reopened, ready_for_review, or
   the label `opencode-review`), or `workflow_dispatch` with a PR number.
   Drafts are skipped. Automatic runs happen only for OWNER/MEMBER/COLLABORATOR authors and
   only for a PR into the default branch: a PR into an integration branch gets tier 1 only
   (#1298), and the label still reviews any base. A maintainer adds the label to review
   anyone else's PR.
2. `review-pr` reads the PR and its head SHA. If a bot review that carries
   `<!-- opencode-review:sha=<head> -->` already exists, it stops (no duplicates on
   re-runs). The label or `force` overrides this.
3. It checks that the relay and the gateway answer (`GET /v1/models`) and fails fast
   with a clear `::error::` if they don't.
4. It fetches `pulls/N/files` (patches) and the full new contents of changed text files
   through the API (budget: 160k characters of diff and 160k of context). Each diff line is
   numbered with its new-file line. A PR whose files are all binary, pure renames or mode
   changes is still reviewed, on its title, description and file list, so it gets a verdict
   and a relevance judgement (#1419). A PR with text left out for size gets a review with no
   verdict line, because unexamined text must not read as clean to the gate.
5. `opencode run --agent pr-reviewer` runs in an empty temp dir, with a scrubbed environment
   (no GitHub token), and the bundle on **stdin**. It makes up to 2 attempts. Do not use `--file`: opencode cuts
   large attachments (a ~100k-token bundle arrived as 17k tokens).
   Each `opencode run` first takes a host-wide slot, and a gateway 429 is retried without
   spending an attempt (see "Gateway limits" below).
6. The reply must be one JSON object. Findings are checked: severity
   critical/high/medium only, a disposition (`must-fix` or `suggestion`), at most 50, deduplicated, `@mentions` and HTML comments
   neutralized. Each `path:line` is matched against the lines that are actually commentable
   in the diff. Findings that match are posted inline; the rest go in the review body.
7. Before posting it checks again that the PR head is unchanged and that no review exists
   for this commit. Then it posts one `COMMENT` review (never APPROVE or REQUEST_CHANGES).
   If GitHub rejects an inline position (422), it posts everything in the body instead.
8. `concurrency: opencode-review-<repo>-<pr>` with cancel-in-progress: a new push cancels
   the review of the old commit.

## Follow-up reviews converge (#394)

Before #394 every push got a fresh full review, and the model reported only its top one to
three findings (its reasoning showed it dropping candidates it judged "speculative"). Each round
then surfaced a different few: PPMA #381 went through 12 rounds and never got a clean review.
Now:

- **One pass reports everything.** The prompt asks for every real defect (up to 50), most severe
  first, and says why: a finding held back comes back as next round's "new" finding.
- **Must-fix or suggestion.** Every finding has a disposition. critical/high are always
  `must-fix`; a medium is a `suggestion` unless the model names the realistic case where it
  breaks the change. The review starts with a **verdict**: `✅ no blocking findings` or
  `⛔ N blocking finding(s): F3, F7`.
- **A ledger per PR.** Each review stores its findings (ids `F1`, `F2`, …, status, disposition)
  in a hidden `<!-- opencode-review:state=… -->` comment in its body. The next review reads it
  from the latest review posted by the workflow (a bot) or by the repo owner (a hand run), plus
  the replies on each finding's inline thread and the PR comments posted since. Reviews from
  before #394 have no state: their inline comments and body are parsed instead.
- **The delta.** The diff lines changed since the last reviewed commit (compare API, intersected
  with the PR's own diff, so a merge of the base branch adds nothing) are marked with `*` in the
  bundle. A new finding blocks only if it is critical/high, or a must-fix on a changed line.
  Mediums on unchanged lines go to a collapsed "Suggestions on lines this round did not change"
  section, not inline.
- **Earlier findings.** The model says for each open one whether it is `fixed`, still `open`, or
  `answered` (the author's reply holds). A still-open must-fix keeps blocking; one the model does
  not mention stays in the ledger but does not block. A finding restated in new words is merged
  into the earlier entry; a re-raised answered or dismissed medium is dropped.
- **You have the last word.** Resolving a finding's inline thread on GitHub dismisses it: it is
  never raised again and never blocks.
- **Nothing to review.** If no line of the PR's diff changed since the reviewed commit (only a
  base-branch merge), no model is called: a short review restates the verdict for the new head.
- **Rebase or force-push.** The old commit is no longer an ancestor, so the delta is unknown:
  the whole diff is reviewed against the ledger, and only new critical/high findings block.
- **Measured.** Each round appends `{round, sha, blocking, delta_lines, new, in_scope,
  elsewhere, repeats, dropped, fixed, answered, …}` to the state's `history` (and to the job log
  as `round: {...}`), and the body has a one-line summary of it.

Diagnostics: `REVIEW_DRY_RUN=<file>` writes the review payload to a file instead of posting
(and allows closed PRs); with `REVIEW_IGNORE_HISTORY=1` it reviews as if for the first time.

## Relevance re-checks (#1027)

Every PR review also judges whether the PR still applies to current main and its linked
Issues. The body puts the judgement directly after the verdict line (`Relevance: ✅ still
applies…`, `⚠️ may be stale: <reason>`, or `not judged`) and, next to the sha marker, carries
`<!-- opencode-review:relevance=<current|stale|unknown> since=<timestamp> -->`. A stale
relevance does not create a blocking finding.

The gate asks for a fresh judgement by posting an issue comment as `github-actions[bot]`:

    <!-- opencode-relevance:request sha=<head> since=<timestamp> -->

`review-pr` reviews the head again when that request is newer than the newest review of the
same sha, with the usual ledger/follow-up continuity. `since` is the request's checkpoint,
else the PR's `created_at`.

The bundle then has a bounded "Relevance context" section, inside the untrusted-data
delimiters: up to 40 PRs merged into main since `since` (at most two pages, 60 changed paths
each, 40 file-list calls) with overlapping paths marked `*`, and up to 5 linked Issues from
the PR body (title, state, body capped at 4000 characters). The model judges only from that
data; it never changes the findings or the verdict.

## Security model

A repo-scoped self-hosted runner accepts jobs from **any** workflow in that repo. So
anyone with write access to `Jianyu010/gpu_daemon` or `Jianyu010/PPMA` can run code on
hp-laptop by pushing a workflow that targets `opencode-review`. No workflow design can
prevent that. The controls below limit what such code, or a malicious PR, can reach.

| Control | How |
|---|---|
| PR cannot change what runs | `pull_request_target`, so the workflow comes from the default branch; review logic lives on the box, not in the repo |
| PR code is never executed | no checkout; the diff and files are fetched as API data; no third-party actions |
| Prompt injection has nothing to act with | the OpenCode agent has every tool denied (`"*": false`, permission `"*": "deny"`); it runs in an empty dir, so no AGENTS.md or project config is loaded |
| Model output is untrusted | strict JSON parse, schema and length caps, anchored only to real diff lines, mentions neutralized, posts COMMENT only |
| No credentials in the sandbox | the API key stays in `~/.config/opencode/opencode.jsonc` outside the jail; `csi-relay` adds it. Jobs see only the short-lived `GITHUB_TOKEN` (`contents: read`, `pull-requests: write`) |
| Filesystem isolation (no sudo, so bwrap instead of a separate user) | the jail sees `/usr` and `/etc` read-only, a private `/tmp` and `/run`, a per-instance `$HOME`, and the review code read-only. **Hidden:** `~/.ssh` (GitHub push key, `gpu_node` access), the opencode API key, `~/software` clones, `oc-task` jobs, `/home/jylong`, `/var`, D-Bus and systemd sockets |
| Process isolation | own PID, IPC and UTS namespaces, `--new-session`, `--die-with-parent` |
| Repo restriction | one runner per repo (repo-scoped registration), only the two designated repos |
| Supply chain | runner tarball verified against the SHA-256 in the release notes; opencode pinned to 1.18.32 |

**Residual risks (accepted, or yours to decide):**
- The jail shares the host network. A job can reach the company network and
  `127.0.0.1:18081` (the relay, so it can use the LLM quota). Without root, network
  filtering is not possible.
- Anyone with write access to a target repo can run code inside the jail. Keep those
  collaborator lists to people you would trust with a shell on hp-laptop. gpu_daemon has 8
  collaborators; PPMA has 26.
- Runner auto-update writes into the runner dir. That is GitHub's signed update channel.

## Setup from scratch (what was done)

All commands run on the Mac and reach the box through `ssh jump@hp-laptop` (pgyclient
tunnel). This is needed only for administration.

```bash
# 1. pinned opencode for the jail
ssh jump@hp-laptop 'mkdir -p ~/opencode-review/opencode && cd ~/opencode-review/opencode && npm init -y >/dev/null && npm install opencode-ai@1.18.32'
# 2. deploy code (keeps the opencode/ install)
rsync -a --exclude opencode/ --exclude __pycache__ ./ jump@hp-laptop:opencode-review/
# 3. relay that holds the key (already present: ~/bin/csi-relay, 127.0.0.1:18081)
ssh jump@hp-laptop '~/bin/csi-relay status'
# 4. runner tarball: github.com is often blocked from the box, so download on the Mac
#    and copy it to ~/gh-runner/.cache/ (install-runner still checks its sha256)
# 5. register one runner per repo; the token is piped, never printed
gh api -X POST repos/Jianyu010/gpu_daemon/actions/runners/registration-token --jq .token \
  | ssh jump@hp-laptop '~/opencode-review/runner/install-runner gpu-daemon Jianyu010/gpu_daemon'
# 6. start on boot and recover from crashes (no sudo and no linger, so cron instead of systemd)
ssh jump@hp-laptop '(crontab -l 2>/dev/null | grep -v runner-ctl; \
  echo "@reboot /home/jump/opencode-review/runner/runner-ctl boot"; \
  echo "* * * * * /home/jump/opencode-review/runner/runner-ctl ensure") | crontab -'
# 7. add .github/workflows/opencode-review.yml (copy PPMA's) to the repo's default branch
#    (pull_request_target only fires once it is there)
```

### Internal API configuration

- The key lives only in `~/.config/opencode/opencode.jsonc` on hp-laptop (mode 600). It is
  never copied, printed, or put in GitHub secrets.
- `csi-relay` (stdlib Python, loopback only) reads it and adds `Authorization` to
  requests for the company gateway. It logs method, path and status only.
- The reviewer config uses `baseURL: {env:REVIEW_LLM_BASE_URL}` (set in the runner's `.env`)
  and a dummy key.
- To rotate the key: edit `opencode.jsonc` on the box, then `~/bin/csi-relay stop; ~/bin/csi-relay start`.
- To change the model: edit `OPENCODE_REVIEW_MODEL` in `~/gh-runner/<inst>/.env` and
  declare the model in `config/opencode.json`, then `runner-ctl restart <inst>`. Check
  served ids with `curl -s 127.0.0.1:18081/v1/models | jq -r '.data[].id'` (the ids are case-sensitive).

## Operations

```bash
ssh jump@hp-laptop '~/opencode-review/runner/runner-ctl status'      # relay, supervisors, last runner event
ssh jump@hp-laptop '~/opencode-review/runner/runner-ctl logs gpu-daemon 80'
ssh jump@hp-laptop '~/opencode-review/runner/runner-ctl restart all'
ssh jump@hp-laptop '~/opencode-review/runner/runner-ctl stop ppma'    # stays stopped (cron respects it)
gh api repos/Jianyu010/gpu_daemon/actions/runners --jq '.runners[]|"\(.name) \(.status) busy=\(.busy)"'
gh workflow run opencode-review.yml -R Jianyu010/gpu_daemon -f pr=123 -f force=true   # manual review
```

Recovery:
- **Runner crash or exit**: the supervisor restarts it after 15 s.
- **Supervisor dies**: the cron `ensure` job restarts it within a minute.
- **Reboot**: cron `@reboot` waits for DNS, then starts the relay and all runners.
- **Network drop**: the runner retries its GitHub connection by itself; if it exits, see above.
- Logs rotate at 20 MB, and runner `_diag` files older than 14 days are pruned.

Remove a runner: `runner-ctl stop <inst>`, then
`gh api -X POST repos/OWNER/REPO/actions/runners/remove-token --jq .token | ssh jump@hp-laptop 'cd ~/gh-runner/<inst> && read -r t && ~/opencode-review/runner/runner-sandbox <inst> ./config.sh remove --token "$t"'`.

## Troubleshooting

| Symptom | Check |
|---|---|
| Job stays "Waiting for a runner" | `runner-ctl status`; `gh api repos/O/R/actions/runners` shows offline. Is the box up and its Wi-Fi up? Has the box suspended (see below)? |
| `LLM gateway unreachable at http://127.0.0.1:18081/v1` | `~/bin/csi-relay status` (cron restarts it within a minute); the box may be off the company network |
| `LLM gateway check failed: HTTP 401/403` | key expired or rotated; update `opencode.jsonc` and restart the relay |
| `opencode timed out` | gateway slow; check `~/.csi-relay.log` and the gateway, or raise `OPENCODE_REVIEW_TIMEOUT` in `.env` |
| `model reply contained no valid JSON` twice | the error now quotes the start of the reply; usually a transient gateway hiccup, so re-run (label or *force*) |
| Review posted with "Inline placement was rejected" | GitHub refused a line; the findings are in the body. Harmless |
| No review on a PR from an outside contributor | by design: add the `opencode-review` label |
| Re-run did nothing | by design: that commit already has a review. Use `force` or the label |
| `opencode run` hangs forever | stdin was not `/dev/null`: `opencode run` waits for EOF on a non-TTY stdin |
| opencode "Model not found: csi/..." | `OPENCODE_CONFIG` not set, or the model is not declared in `config/opencode.json` |

## Known host limitations (need someone with sudo or a desktop session)

- **Suspend:** logind ignores lid and idle (`/etc/systemd/logind.conf.d/99-hp-laptop-always-on.conf`),
  but `/sys/power/suspend_stats/success` showed 2 suspends since the last boot. A desktop
  session can still suspend the box, and user `jump` cannot hold a sleep inhibitor. Fix
  (admin): `sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target`.
  Alternatively, in the logged-in GNOME session:
  `gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 'nothing'`.
- **github.com is unreliable from the box** (the Actions endpoints and api.github.com are fine).
  This affects only first-time runner downloads; runner self-updates may also need it.
- **No sudo:** no dedicated OS user and no systemd units, so the jail uses bwrap and startup uses cron.

## Acceptance test results (2026-10-14, Jianyu010/gpu_daemon, test PR #235, closed)

| Test | Result |
|---|---|
| Open a PR | ✅ `pull_request_target` job ran on `hp-laptop-gpu-daemon`; review posted ~1 min after open |
| Introduce clear bugs | ✅ 5/5 planted bugs reported inline on the right lines (command injection, path traversal, file-handle leak, off-by-one/div-by-zero, unsynchronized check-then-act) |
| Re-run unchanged PR | ✅ `::notice::Commit … already has an OpenCode review; skipping`; still 1 review |
| Push a new commit | ✅ fresh review for the new head SHA |
| Clean PR | ✅ "No substantive issues found." plus a 2-sentence summary |
| Disconnect internal API (relay stopped) | ✅ failed in 1 s: `LLM gateway unreachable at http://127.0.0.1:18081/v1 … Is csi-relay running…`; nothing posted |
| Reconnect internal API | ✅ re-run succeeded and posted a review |
| Restart hp-laptop | ⚠️ simulated (no sudo, so no real reboot): killed `Runner.Listener` → supervisor restarted it in 15 s; killed supervisor → `runner-ctl ensure` restarted it; stopped everything, then ran the `@reboot` command in cron's empty env → relay and runner back, **online in GitHub ~2 min later** (GitHub expires the stale session: "Conflict. Retrying until reconnected"). **A real reboot is still untested.** |
| Disconnect pgyclient | ✅ tunnel down (Mac could not reach hp-laptop); a push still produced a review in 30 s |
| Disconnect primary computer | ✅ covered by the test above: the Mac only did a `git push`, which could come from anywhere. Execution never touches it |

Notes:
- Model run-to-run variance: a forced re-review of the same clean commit once added a
  defensible medium finding ("queue has no drain path"). Temperature is 0.1.
- Latency: DeepSeek-V4-Pro took 50–60 s for a small PR; DeepSeek-V4.1-Flash took 13–15 s.

## Push reviews (2026-10-16 to 2026-10-22, removed in #1217)

The workflow used to run on `push` to any branch too, reviewing a branch with no PR and taking a
runner job on every push to a draft only to skip it. A branch is work in progress until its PR is
ready for review, so there is no `push` trigger any more: the first review comes with
`ready_for_review` (or the `opencode-review` label, or a dispatch). `review-pr`'s push mode (`review_push`)
is unused until a trigger needs it again.

## Jianyu010/PPMA (transferred from ThinkFlowLab on 2026-10-16)

Runner `hp-laptop-ppma` is registered and online. The workflow was merged to `main` via PR
#240. PPMA's own workflows (CI, Gate, PR hygiene, Nightly, Release contracts) are left on.

## Acceptance tests, 2026-10-16 (Jianyu010/PPMA, test PR #302, closed)

| Test | Result |
|---|---|
| Push buggy code to a new branch (no PR) | ✅ 5 annotations on the commit's check (critical pickle RCE, 2 races, div-by-zero, unjoined threads) |
| Second push to that branch | ✅ only the new commit reviewed (`31a9..3fbd`); caught the file-handle leak |
| Push to a branch with an open PR | ✅ push run skipped ("branch has open PR"); the PR run posted a fresh review |
| Merge a PR to `main` | ✅ push run skipped ("commit comes from merged PR #240") |
| Open a PR | ✅ inline PR review on `hp-laptop-ppma` |
| Large PR (gpu_daemon #231, ~100k tokens) | ❌ once (before the fix), then ✅: bundle now goes via stdin, so the model sees all of it; ~5 min with Flash |

## Limits and settings (2026-10-16/17)

Set in **`~/opencode-review/settings.env`** (source: `settings.env` in this repo, deployed by
rsync). `review-pr` reads it at the start of every review, so changes apply to the next review
with no runner restart, and it overrides the runner's environment. Only the keys below are
read. Each runner's own `.env` holds just `LANG`, `OPENCODE_REVIEW_HOME` and `REVIEW_LLM_BASE_URL`,
and runners read that file only at start.

| Setting | Value | Why |
|---|---|---|
| `REVIEW_CONTEXT_TOKENS` | 1048568 | Flash's measured input limit (HTTP 400 above it) |
| `REVIEW_BATCH_TOKENS` | 70% of the above | tokens per request; the diff is packed first, context fills the rest; bigger PRs are split |
| `REVIEW_MAX_BATCHES` / `REVIEW_PARALLEL` | 8 / 3 | upper bound on requests per review / how many run at once |
| `REVIEW_OUTPUT_TOKENS` | 131072 | sets `OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX`; opencode's default of 32k made big reviews return nothing (all of it went on reasoning) |
| `REVIEW_DEADLINE` | 1800 | whole review; past it a "timed out" review comment is posted (no dedupe marker, so the label retries) and the job **succeeds** |
| `OPENCODE_REVIEW_TIMEOUT` | 1800 | per attempt; also capped by the deadline. A retry starts only if ≥60 s remain |
| workflow `timeout-minutes` | 35 | deadline plus setup |
| `OPENCODE_REVIEW_MODEL` | `csi/DeepSeek-V4.1-Flash-1017` | must also be declared in `config/opencode.json` |
| `REVIEW_MAX_FINDINGS` | 50 | findings kept per review; 15 cut one-pass reviews short (#394) |
| `REVIEW_SLOTS` | 4 | this install's `opencode run`s at once when no schedule is set (#927); 0 = unbounded |
| `REVIEW_SLOTS_SCHEDULE` | `00:00=4,17:00=10` | this install's slot count by box local time, capped by the key's window (10 / 20); see below (#1132) |
| `REVIEW_RATE_LIMIT_WAIT` | 900 | seconds a review retries gateway 429s before it is reported as not run yet (#927) |

Provider timeouts in `config/opencode.json` are raised to 1 h (`timeout`, `headerTimeout`,
`chunkTimeout`). csi-relay sends nothing until the gateway finishes, and opencode's default
5-minute header timeout cut long reviews off and retried them.

Measured: Flash reviews of small PRs take 15–20 s; PPMA #230 (~350k input tokens, 57k reasoning)
took 381 s; a 612k-token batch took 233 s. Over 18 PR runs: median 3 min, p75 6.6 min (including
queue time).

## Gateway limits: slots and 429s (#927)

Every review on the box shares one gateway key, which allows **10 parallel requests**
(`max_parallel_requests`); oc-task jobs use it too. Each `opencode run` holds one request open
for its whole run, and a review runs up to `REVIEW_PARALLEL` of them. On 2026-10-20 five reviews
at once used all 10, and each spent both attempts (~5 minutes each, opencode retries 429s itself)
on `Rate limit exceeded`, failing correct PRs. Now:

- **Slots.** Before each `opencode run`, `review-pr` takes an exclusive `flock` on one of
  `slots/1` … `slots/<count>`, and logs `got review slot 3 of 4`. The jail mounts the tool
  read-only, and a lock on a read-only file works across jails; the lock goes with the process,
  so a killed review never keeps a slot. When all are busy the review queues (`all 4 review
  slots are busy; queueing` in the job log).
- **Schedule (#1132).** The key allows 10 parallel requests before 17:00 and 20 from 17:00, box
  local time (hp-laptop is Asia/Shanghai, UTC+8; the jail binds `/etc`, so it sees the same
  clock). `REVIEW_SLOTS_SCHEDULE=00:00=4,17:00=10` gives an install's count per window (the last
  window wraps past midnight); without it, `REVIEW_SLOTS` is the count. Either is capped by the
  key's limit in the current window, and `slots/` ships 20 files. The count is read again at every
  acquisition, so a queued review takes an evening slot at 17:00. A bad schedule logs a
  `::warning::` and falls back to `REVIEW_SLOTS`. `REVIEW_SLOTS=0` runs unbounded even with a
  schedule. When fewer slot files exist than the count (a shared set not extended, a read-only
  `slots/`), the review logs `::warning::only 4 of 10 review slot files exist` and uses those.
- **Shrinking count.** A review holding slot n keeps it when the count drops below n (at 00:00);
  only new acquisitions are limited to 1 … count. So for the length of an in-flight run (at most
  `OPENCODE_REVIEW_TIMEOUT`) the box can briefly use more than the morning limit; a 429 then is
  retried like any other (below).
- **Installs.** Each install has its own `slots/` and `settings.env`, and their counts together
  must stay within the key's limit, with headroom for oc-task jobs:

  | Install | Repos | Schedule | Before 17:00 / from 17:00 |
  |---|---|---|---|
  | `~/opencode-review` | PPMA, gpu-daemon | `00:00=4,17:00=10` | 4 / 10 |
  | `~/opencode-review-nrpg` | novel_to_rpg | `00:00=2,17:00=4` | 2 / 4 |
  | `~/opencode-review-tweakie` | tweakie | `00:00=2,17:00=4` | 2 / 4 |
  | total | | | 8 of 10 / 18 of 20 |

  The nrpg and tweakie copies live inside their runners' sandbox homes, and their `slots/<n>` are
  hardlinks of one shared set (`~/gh-runner/<x>-review-slots/<n>`, one flock set for all their
  runners): create `1` … the evening count there when the schedule grows. `review-pr` never creates
  a slot file in a shared set (one whose `slots/1` has more than one link); it warns instead.
- **429s.** A rate-limit error is retried after a pause and does not count as one of the two
  attempts: until "Limit resets at" when that is at most 5 minutes off, else 30, 60, 120, 240 s.
  The gateway labels its local time (UTC+8) as UTC, so whole hours are dropped from that
  difference. Retrying stops after `REVIEW_RATE_LIMIT_WAIT` seconds (900; the rate-limited runs
  count).
- **Not run yet.** When no slot frees up or the limit does not clear before the deadline, nothing
  is posted and the job **succeeds** with a `::warning::OpenCode review not run yet` naming the
  cause. `merge-gate` then reads "no OpenCode review of this commit yet", and its 15-minute sweep
  (`scripts/ci_gate.py` `rerun_review`) re-runs that review run once it has been over 10 minutes,
  up to attempt 3; the status then ends "review re-run (2/3)".
  Without slot files (and `REVIEW_SLOTS` > 0) a review fails closed with an `::error::`.

## Runners

| Repo | Runners |
|---|---|
| Jianyu010/gpu_daemon | `hp-laptop-gpu-daemon` |
| Jianyu010/PPMA | `hp-laptop-ppma`, `-ppma-2` … `-ppma-5` (5 jobs at once) |

Each runner takes one job at a time, so add runners for parallelism:
`gh api -X POST repos/OWNER/REPO/actions/runners/registration-token --jq .token | ssh jump@hp-laptop '~/opencode-review/runner/install-runner <name> OWNER/REPO'`.
Remove one with `runner-ctl stop <name>` and `config.sh remove` (see Operations).
