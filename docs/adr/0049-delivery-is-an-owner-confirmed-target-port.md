# ADR-0049: Delivery is an owner-confirmed, recorded step behind a target port

- Status: Proposed
- Date: 2026-10-28

## Context

ADR-0047 Phase 1 lets a code mission change an approved checkout and have PPMA collect the
result as `mission.patch` and `mission-commits.txt`. ADR-0047 decision 5 leaves the next step
undecided: nothing pushes the branch or opens a pull request, so after the Core reviews a working
change the owner still does the mechanical part by hand. #1826 asks for that step, and asks for
it in a shape that is not specific to GitHub pull requests.

Four constraints shape the answer:

- **The mission holds no credential.** Handing the agent a push token would undo ADR-0047's
  boundary, and would let a model's mistake leave the machine without review (invariant 4,
  ADR-0029 decisions 3 and 6).
- **The Core is the only commit authority** (invariant 3), and no component imports an adapter
  package (invariant 6). A delivery step that reads its own state or calls GitHub from the
  Runtime would break both.
- **A person confirms.** Hiding a GitHub write behind a timer or a model's proposal would make
  publication a side effect of inference. It is an owner decision after review.
- **Trying twice must be harmless.** A crash between the external write and the state commit, or
  an impatient second click, must not open a second pull request or move a branch under review.

## Decision

1. **Delivery is a port, not a GitHub feature.** `ppma/common/delivery.py` defines
   `DeliveryTarget` (`name`, `repository(target)`, `deliver(request)`) and the value types
   `DeliveryRequest` / `DeliveryReceipt`. It imports no component, so a target can be written
   without the Core or the Runtime. Concrete targets live beside the composition root and only
   `ppma.bootstrap` wires them (invariant 6); the Runtime depends on the protocol. The request
   carries the code-change payload (a patch and the revision it applies to); a future delivery
   kind widens the request without changing the authorization rule or the record.

2. **PPMA delivers committed artifacts, not the live workspace.** `OutboundDelivery.request`
   reads the dispatch's committed `mission.patch` and `mission-base.txt` through
   `MissionArtifacts` (the same store `/_local/artifacts` serves). Delivery therefore works after
   the workspace is reclaimed, survives a restart, and never touches the mission's clone. A
   dispatch must be `completed`; the patch must be non-empty and at most 8 MiB, and the base must
   be a commit hash. The Runtime gives the target the bytes, the base, the branch, and the title
   and body the owner wrote — nothing else, and no credential.

3. **Only the owner starts a delivery.** `POST /_local/deliveries` on the owner-authenticated
   loopback router asks for one delivery; `GET /_local/deliveries` lists the space's records.
   Nothing in the Runtime scans for work to deliver: no timer, no model proposal, no event turns
   into an external write. The inbox may also propose an immutable Feed confirmation through `inbox.deliver_mission`
   (#1952), after reading `inbox.list_deliverable_missions`. Its owner-authenticated confirmation
   route invokes the same service only after an explicit Allow bound to the complete preview.
   Model proposals, app events, free-text answers and timers cannot approve that confirmation.
   Both entry points supply owner-confirmed title/body; the app records the resulting URL/error
   through normal command outcomes.

4. **The record is the idempotency key.** `core/delivery.py` derives a delivery id from
   `(dispatch_id, target)`, so the same confirmed request always names the same record. A
   `DeliveryRecord` under `deliveries/` is committed through `commit_mission` with
   `actor="delivery"` — `requested` before the external write, then `succeeded` (with URL and
   commit) or `failed` (with its reason and whether a retry can help). A repeated request that
   finds `succeeded` returns the record without calling the target; a retry after a failure keeps
   the same id, branch, `created_at`, **and the title, body and base of the first attempt**, even
   when the owner edits the form before clicking again. The commit message is part of the commit
   object, so reusing them is what makes the target's deterministic commit a no-op rather than a
   different commit on the same branch. A crash between the external write and the result commit
   leaves `requested`, and the retry converges on the same branch. One `asyncio` lock per delivery
   serializes two simultaneous clicks in one process.

5. **A repo-bound target and the dispatch must name the same repository.**
   `adapter.repository(target)` is compared with the dispatch's work key
   (`missions/checkout.work_repository`). A mismatch refuses before any external write, even if
   the owner typed the wrong target. A target that returns `None` (a webhook, say) is not
   repo-bound and is not restricted to repository work; its record's `repository` is then `None`.

6. **GitHub is the first target, and it opens a draft only.** `ppma/runtime/outbound_github.py`
   accepts `github://owner/name[?base=branch]`, checks through the API that the recorded base
   commit exists on GitHub (an approved checkout can be ahead of the pushed repository; the
   refusal names the base and says to push it first, because no retry can create it), fetches it,
   applies the patch with `git apply --binary --index` so a path `.gitignore` matches is still
   committed, pushes `ppma/mission/<dispatch>`, and opens a **draft** pull request through
   GitHub's REST API with the standard library. It never merges, never force-pushes and never
   writes outside the `ppma/mission/` namespace. A push that finds its own commit on the branch
   is a no-op; a branch with other content is a non-retryable refusal. A `422` on PR creation is
   adopted when an open PR with the same head exists.

   The token comes from `PPMA_GITHUB_TOKEN` at call time and reaches Git through
   `GIT_CONFIG_COUNT`/`GIT_CONFIG_KEY_n`/`GIT_CONFIG_VALUE_n`, never argv, the remote URL or
   `.git/config`; the child environment is stripped of the variable, and every message is
   scrubbed of the token before it is recorded or logged. The child is also isolated from the
   owner's Git configuration: an empty global config, no system config, empty hooks directory,
   `commit.gpgsign=false`, and no inherited `GIT_DIR`/`GIT_WORK_TREE`/`GIT_INDEX_FILE` pointers.
   Otherwise signing would change the SHA on every attempt and the owner's hooks and filters
   would run with the bearer token in their environment (review F2). The commit message reaches
   Git as a file (`git commit -F`), so a body up to `MAX_BODY_CHARS` never meets the Windows
   command-line limit, and the API request declares `Content-Type: application/json` so GitHub
   parses the payload.

7. **What is deliberately absent.** There is no automatic recovery scan for `requested`
   records after a restart (a repeated request is the recovery), no merge, and no delivery kind other than a code change.

## Consequences

- The issue → mission → reviewed patch → owner confirmation → draft PR loop closes without the
  agent holding a credential, and the commit record names who asked, for what dispatch, to which
  target, and what the target established.
- The Runtime stays target-neutral: a new destination is a new `DeliveryTarget` plus one wire in
  `bootstrap`, not a change in the Runtime, Core, or API. The record schema is shared, so a new
  target gets idempotency, history and the repository binding for free.
- Delivery is a GitHub write that a person can trigger, so it is visible and auditable; but the
  route is owner-only and loopback-only, and the token is the owner's, with whatever scope they
  granted it. A token that can push anywhere is a token that can push anywhere.
- The draft PR is the safe default: merging is a second, human decision outside PPMA. A target
  that cannot express a draft (for example a webhook) must document its own equivalent.
- `ARCHITECTURE.md` gains the delivery step, `docs/contract.md` names the two local routes, and
  `.env.example` documents `PPMA_GITHUB_TOKEN` next to `PPMA_MISSION_CODE`.
- An interrupted delivery leaves a `requested` record; the retry is safe by decision 4, but the
  GUI does not yet show it, and no background job completes it.


## Owner-local publication proposals (#1952)

This extends ADR-0033 Amendment 2's owner-local UI classification to exactly
`inbox.list_deliverable_missions` and `inbox.deliver_mission`, only targeting native `inbox` in
owner space `me`. These commands read retained results or prepare an immutable confirmation;
receiving either command never invokes an external target. Treating preparation as egress would
ask the owner to clear PPMA's own Feed before the owner could inspect what publication means.
No wildcard `inbox.*` exemption is introduced. Every other app, inbox tool, space and engine
clearance continues to use the existing flow policy; no pinned clearance is overwritten.

The subsequent external write is a one-result owner decision, just as with the existing local
delivery API. The card shows the exact repository, task, title/body, base, patch digest and a
patch download. Its digest binds these server-held values and its command id. Only the existing
owner-authenticated confirmation endpoint accepts Allow; neither model text nor a normal
`ui.ask` answer can approve publication. Stale/expired cards and changed artifacts fail closed.
The target receives no credential through the model command; it reads the owner's existing
publication credential at execution time. This does not grant a reusable egress clearance.
