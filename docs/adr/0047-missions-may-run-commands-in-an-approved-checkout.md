# ADR-0047: A mission may run commands in an approved checkout, and PPMA collects what it changed

- Status: Proposed
- Date: 2026-10-27

## Context

ADR-0029 decision 3 keeps missions proposals, and decision 6 lets a harness write only inside its
workspace. ADR-0044 and #862 then let a mission read the owner's repository: with
`PPMA_MISSION_REPOS` approving a local work tree, a dispatch whose work is a
`code://github/<owner>/<repo>/issues|pulls/<n>` key starts with that repository's tracked `HEAD`
staged at `repo/` (`missions/checkout.py`). The staged tree has no `.git` directory and no
credentials.

That checkout is readable and editable but not runnable. `MISSION_TOOLS`
(`bootstrap/wiring.py`) grants `Read`, `Write`, `Edit`, `Glob`, `Grep` and no `Bash`, so a mission
that fixes a bug cannot run the test it just changed, and one that changes three files cannot
commit them. What reaches the Core is a set of edits it must apply and verify itself. On a real
defect the mission therefore reports what it would do rather than showing that it works — and
since it cannot push, the owner does the mechanical part by hand anyway (#1466).

The obvious fix — give the agent every tool and let it push — crosses three lines the tree keeps
on purpose: the agent would hold a credential (invariant 4's boundary already assumes it does
not), its writes would leave the machine without a review (ADR-0029 decisions 3 and 6), and the
container isolation that decision 8 still reserves for real tools would be bypassed on Windows,
where no sandbox exists and the desktop tray toggle can turn sandboxing off entirely.

Two things can be given without crossing them: the ability to *run* what it changed, and a way
to hand the result back as a diff. Neither needs a remote, a credential, or permission to write
outside the workspace.

## Decision

1. **Code execution is a separate, owner-set opt-in.** `PPMA_MISSION_CODE` (`on|off`, default
   `off`) is read once at build (`bootstrap/missions.py:mission_code`); an unreadable value
   refuses to start, like `PPMA_MISSION_REPOS`. With it off, nothing below changes. The setting
   is deliberately separate from `PPMA_MISSION_REPOS`: approving a read-only checkout is not
   approving execution in it. Commands run on the host as the owner's user; the setting is the
   owner saying they accept that for the repositories they approved.

2. **An approved checkout in code mode is a self-contained clone, not an export.**
   `stage_clone` makes a `--no-local --depth 1` clone into a private directory on the workspace's
   filesystem, then, before moving it into place:

   - removes `origin` and the `FETCH_HEAD`/`ORIG_HEAD` refs, so no path or URL back to the owner's
     work tree and no push destination survives;
   - sets a mission identity (`PPMA mission <mission@ppma.invalid>`), so commits work without the
     owner's Git identity and are visibly not the owner's;
   - switches to a fresh `mission/<dispatch>` branch (`mission_branch`), stable across a resume.

   It keeps tracked files only (a clone has no untracked files), refuses a branch Git would
   refuse, and refuses a clone larger than the existing 512 MiB bound. A `revision` other than
   `HEAD` still takes the credential-free archive export. A resumed attempt keeps the checkout it
   was working on, as before.

3. **`Bash` is granted to a workspace that holds a real `.git`, nothing wider.**
   `bootstrap/wiring.py:mission_tools` adds `Bash` only when `repo/.git` is a directory, so an
   archive checkout — or any dispatch the owner did not approve a repository for — keeps the
   file-only scope. The isolation is unchanged: the process still runs under
   `_sandbox.confined` with the mission's wall clock and the deadline's process-group kill.

4. **PPMA, not the agent, collects what changed.** After `CheckoutHarness` runs its inner
   harness in code mode, `_collect_code_result` stages the work tree (`git add -A`, honouring
   `.gitignore`), diffs it against the clone's base commit, and records the local commit log. It
   adds `mission.patch` (`text/x-diff`) and `mission-commits.txt` as artifacts and names the HEAD
   and base in evidence. The agent does not name these: a diff it did not mention is still
   visible to the Core. Both are bounded at 8 MiB with a visible truncation marker, and a
   collection failure becomes evidence on the result rather than losing the run's report.

5. **The result is still a proposal.** Nothing here pushes, opens a pull request, or writes
   outside the workspace, so invariant 4 and ADR-0029 decision 3 hold unchanged. The Core reviews
   the artifacts like any other proposal; getting the commits onto GitHub is a separate,
   deterministic step the owner approves (Phase 2), not something the agent can do.

## Consequences

- A mission can now verify its own change — run the test, the linter, the build — and hand the
  Core a diff plus the commits that produced it, instead of a description of edits.
- The agent still cannot push, so a reviewed change needs an explicit delivery step. Until Phase
  2 lands, the owner applies `mission.patch` (or the mission's commits) to a branch themselves.
- Code mode spends the owner's machine: commands run as their user, without a container. The
  sandbox still hides PPMA's config and data dirs and confines writes to the workspace, but it is
  not a security boundary against a malicious repository's build script. That is why it is an
  explicit `on`, per install, and why `PPMA_MISSION_REPOS` stays a per-repository approval.
- `docs/contract.md` and `ARCHITECTURE.md` (Missions) carry the setting; `.env.example` documents
  it next to `PPMA_MISSION_REPOS`.
- Phase 2 — a deterministic executor that pushes the branch and opens a draft PR after the
  owner's confirmation, with a scoped token, and the connector tools it needs — is not decided
  here.


## Amendment 1 — Native tools for every mission (2026-10-30, #1466)

Owner-directed change: task execution is general, not reserved for code checkouts. A PPT
mission returned HTML plus an unexecuted generator because the five-tool allowlist excluded
shell. The owner explicitly requested removal of that task-level restriction for all missions.

This supersedes decision 3 and the execution-opt-in part of decision 1. Every Claude Code
mission uses `--tools default`, with named headless approvals for Bash/PowerShell, file and
notebook editing, web fetch/search and native delegation. `default` is a tool-selection preset,
not an allow rule; an unanchored `*` allow rule is also invalid. The adapter supplies named
approvals without `bypassPermissions`, so managed CLI deny rules remain effective. Tools added
by future CLI versions may require an adapter approval update; availability and provider web
support are owned by the installed engine, not promised universally by PPMA.

`PPMA_MISSION_CODE` retains its on/off parsing and default, but now controls only the shallow
clone, local branch and automatic patch/commit collection. Archive exports and empty workspaces
can execute scripts and install dependencies in the workspace without that switch. Repository
approval still controls which owner files are staged, not which tools the engine exposes.

Web fetch and search are the one approval withheld by dispatch sensitivity: the adapter approves
`WebFetch`/`WebSearch` only when the dispatch's labels are all general, and an unstamped dispatch
counts as sensitive, as it does for clearance (ADR-0033). Shell, file and notebook tools stay
approved for every dispatch, because a sensitive task still needs to execute its own workspace
code. Bounding shell egress by host would need an OS network policy no supported sandbox backend
provides — unprivileged bubblewrap cannot filter hosts, Seatbelt cannot match hostnames, and
native Windows has no mission sandbox — so the confined process's network stays as the engine
needs it and that residual is the owner-directed policy recorded here, not a promise that
clearance bounds egress. The capability hints name the web restriction.

The existing Missions -> HyperAgent Harness call path is sufficient. Do not remove Missions'
workspace, lifecycle, budget, cancellation or staging responsibilities. Do not assume all
third-party CLIs provide equivalent isolation: Claude uses PPMA's outer confined process;
Codex retains workspace-write mode and that outer wall; OpenCode retains its build agent and
outer wall. Unsupported sandbox hosts still fail closed unless the owner already selected the
existing unsandboxed mode. No new permission to disable isolation is implied.

Core's inference asks remain tool-free except attachment reads. Host MCP servers, executable
hooks and settings are not imported into missions: native execution is not authorization to
inherit unrelated host integrations or credentials. Clearance, provenance, Core proposal review
and owner-confirmed publication remain unchanged. Native shell/network capability does not
itself enforce application effect policy; PPMA still does not provision publication credentials.

Validation uses fake subprocesses for invocation and capability regression tests. Actual PPT
and web generation, runtime availability and stop/revoke require separate live acceptance;
offline success does not establish that an arbitrary model completed those tasks.

## Amendment 2 — A completed result carries what the engine observed (2026-10-31, #1466)

A mission that narrated work it never executed was indistinguishable from one that ran it. The
transcript's tool activity was retained only for timeouts and failures (the worker's
`ExecutionProgress` diagnostic); a COMPLETED result reached the Core as report text plus the
model's own evidence claims.

`ExecutionProgress` therefore also counts failed tool results, and `run_dispatch` appends one
`PPMA observed: execution progress: …` line to a completed result's evidence when the engine
reported any observation. The line names the selected engine, the last phase, and the tool call,
result and failure counts. It is content-free — no prompt, reasoning, argument, path, output or
exit status — and prefixed so the Core reads it as PPMA's observation, not the mission's claim.
An instrumented engine that reported no tool call gets the explicit sentence `the engine reported
no tool call for this dispatch`: a zero is the engine's report, never proof that no tool ran,
since a stream nobody parsed reports the same zero. A harness that reports no observation (a fake
or in-process ask) adds no line at all rather than asserting a zero.

This changes evidence, not authority: the result is still a proposal the Core reviews, the
attempt still commits nothing, and the counts prove neither completion nor capability. The live
acceptance the issue names — a real PPT or web task, and stop/revoke — remains separate.
