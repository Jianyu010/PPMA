# Manual Weekly rollback rehearsal (#1893)

**Two distinct results:**

- Automated `weekly-YYYY-MM-DD`: created only after the full authenticated
  Weekly PASS in `weekly-checkpoint.yml` (#1284). Manual results never count here.
- Human `weekly-manual-YYYY-MM-DD-<sha12>`: an explicitly human-attested
  **rollback label only**. It is not a test-suite PASS, latest-weekly-pass,
  biweekly candidate, stable release, a waiver of a hard failure or a merge-gate vote.

## Quick operator path (WSL/Linux/macOS Bash)

Install/authenticate `gh`, `git`, `uv`, `make`. Get the **full 40-character SHA**
of a commit on `main` (the chosen Nightly SHA is a good starting point), then:

```bash
bash scripts/weekly-manual.sh FULL_MAIN_SHA --publish
```

The script clones into a new temporary directory, fetches the candidate and
`main` history, **rejects a SHA not ancestral to main before executing any
candidate code**, then checks out the exact detached commit and runs
`uv sync --locked` plus `make check`. It leaves its checkout and a redacted
Markdown receipt naming the candidate SHA, checks, outcome, UTC time, the
`gh` **operator** and the local evidence path (nothing is uploaded and no
transcript or secret enters it). With `--publish`, it posts to
[Issue #1893](https://github.com/Jianyu010/PPMA/issues/1893) **only when the
signed-in `gh` account is `Jianyu010`**. A tester signed in as another account
can still run local checks; the receipt remains local for the owner to post.
The script alone cannot create a tag. This is a short local verification,
**not** a full Weekly.

- `--full` also runs `make soak` and `make live` on the configured real
  engine. It costs actual model calls and is still not the entire scenario matrix.
- If checks fail, inspect the local output and normally fix forward; the receipt
  says `Outcome: FAIL` and the workflow **refuses** it.
- Only when the owner intentionally accepts a known failure for a **manual
  rollback, not release**: add `--overrule`. The receipt then says
  `Outcome: OVERRULE` even if the limited local checks happen to pass; it keeps
  the actual exit code. Explain the decision in the workflow's reason field.
  The failed automated Weekly is still failed.

If `--publish` cannot work, post the receipt manually as an Issue #1893
comment while signed in as `Jianyu010`. Copy the **permalink to that specific
comment**, not just the Issue URL.

## Owner's one-minute manual tag

1. In GitHub **Actions → Weekly manual rollback (attested) → Run workflow**,
   select `main`.
2. Fill: the **same** full SHA, your Issue #1893 evidence comment URL,
   `PASS` or `OVERRULE` **exactly matching the posted receipt**, and a specific
   12–160-character reason with no secrets.
3. Type `MANUAL ROLLBACK ONLY` and dispatch.

The workflow verifies the actual dispatch actor `Jianyu010`, `main`, SHA
ancestry, the author of the evidence comment and the comment's matching SHA and
outcome. It creates an **annotated**, immutable manual-only tag (one per UTC date
and SHA) whose durable message includes actor, evidence URL, evidence body hash,
reason and provenance warning. Repeating the identical attestation is a
no-write success; a conflicting one blocks. The run summary and redacted artifact
identify the channel as **MANUAL / OVERRULE** and carry the operator, the manual
outcome, the evidence-comment URL and the state (`MANUAL_ATTESTED` or `BLOCKED`).

No human or bot should directly create the **automatic** `weekly-YYYY-MM-DD`
tag for a failed Weekly. The automatic observer still needs full authenticated
scenarios + soak + live and an active counted case. Never use a manual-only tag
in `release-ppma.yml` or the candidate freeze.

### Runner activation (one-time administrator action)

This workflow uses the protected `ppma-gate` self-hosted runner, **not** a PR
runner. The PR updates `tools/ci/gate-job-started` with the exact workflow ref
on `main`. Once merged, a runner administrator must install that new reviewed
hook version on the protected host (the procedure in `AGENTS.md` §11). The
repository change alone does not update the host-side hook; never bypass or
disable it to force a dispatch.

### Recovery

If the owner-only job is skipped, confirm `main` was selected and the signed-in
account is `Jianyu010`. If it blocks, inspect its redacted receipt: non-ancestor
SHA, mismatched comment author/outcome, changed evidence, malformed confirmation
or tag collision are deliberate failures. A new UTC day's manual attestation may
create the next manual ref; existing refs are never rewritten or deleted.

A manually run Windows case can also be recorded as a comment on #1893 with
exact SHA and outcome, but this Bash helper is for WSL/Linux/macOS; Windows
platform E2E/manual sign-off for release still belongs to #1288.
