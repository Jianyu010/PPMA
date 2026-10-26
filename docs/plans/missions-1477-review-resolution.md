# PR #1477 review resolution

Sources: [OpenCode review](https://github.com/Jianyu010/PPMA/pull/1477#pullrequestreview-5647212143),
[Jianyu010 integration review](https://github.com/Jianyu010/PPMA/pull/1477#issuecomment-6408341670),
and [follow-up gaps #1492](https://github.com/Jianyu010/PPMA/issues/1492).
The [second OpenCode round](https://github.com/Jianyu010/PPMA/pull/1477#pullrequestreview-5647546688)
added F9–F13 while this repair was in progress; these are included below.

Scope follows Jianyu010's minimal merge bar. The owner's 2026-10-26 instruction accepts ADR-0044
with its explicit implementation gaps and default-off rollout. This table distinguishes a code
fix from an already-correct behavior, a design decision, and deferred work. Deferred never means
implemented or tested. B2 aggregates F1–F6; B3 expands F3 rather than adding another defect.

## OpenCode findings

| ID | Finding | Disposition | Change and evidence |
|---|---|---|---|
| F1 | Recovery omits new `last_control_id` | Fixed | Recovery commits the new control ID with the binding. `test_mission_recovery_review.py` sends READY/PAUSED recovery through the real snapshot projection, protocol inbox and manager; duplicate delivery starts once. |
| F2 | Confirmed revoke stop leaves task/binding running | Fixed | `_lifecycle_record` writes proven execution/binding changes even when lifecycle is already terminal. `test_revoked_task_settles_binding_when_its_stop_is_confirmed`. |
| F3 | Apps can impersonate internal Mission messages | Fixed, using Jianyu010 B3 | Removed the recorded-app-envelope bridge path completely. Doorbell only wakes event scanning. `test_mission_protocol_auth.py` uses real app-token HTTP ingress with a known task/epoch/attempt and a forged task; no mission state or receipt changes. Bridge tests preserve trusted internal submission semantics. |
| F4 | Stop settlement retains Worker `running` | Not reproduced; regression protected | `settle()` already calls `reviewed()` before its stop guard; that clears `running/current`. Seven `test_mission_stop_review.py` cases prove pausing/paused/revoked behavior, pending/transcript retention and repeated explicit resume. No redundant production change. |
| F5 | An ended attempt can switch STOPPED/FAILED | Fixed | Later execution status may only restate the same ended condition. Both terminal-to-terminal changes are refused without changing evidence or sequence (`test_ended_execution_cannot_be_relabelled`). |
| F6 | Revoked task's old resource plan blocks other tasks | Fixed with stronger stop safety | Recovery reads actual lock records and retained unknown/live attempts. A confirmed released revoke no longer creates a phantom conflict; unreleased locks or unknown old attempts still block replacement. `test_mission_recovery_review.py`. The broad `alive` property is not used to discard safety evidence. |
| F7 | Claimed STOPPED resolves control without complete evidence | Fixed | A revoke claiming STOPPED without stopped dispositions for every target remains UNKNOWN/retryable; proven individual stops are retained. `test_incomplete_revoke_evidence_does_not_resolve_control`. |
| F8 | Unbound READY task cannot pause/revoke | Fixed | Idle unbound controls settle atomically inside Core with an audited control and no invented pair or remote ACK. Unknown/live retained attempts remain fenced and keep locks. `test_unbound_controls_review.py` also covers repeated controls. |
| F9 | Global result lock/model-bound sink delays physical stop confirmation | Fixed | Reserve/dedupe bounded proposals under a short lock; never hold it across sink I/O. An ended child confirms stopped independently of review. Host durably stages first, then schedules bounded per-attempt background reviews outside the mechanical drain; shutdown retains staged recovery. `test_result_liveness_review.py`, `test_mission_report_liveness.py`, updated executor regression. Mechanical CAS retry matches the Core's bounded eight-attempt budget; a real competing-commit regression proves one owner control without duplicates. |
| F10 | Pausing/paused/stopped execution can consume buffered input | Fixed, following Jianyu010 B5 | PROCESSING/PROCESSED are refused while pausing or paused and after an attempt stopped or a stop was requested. All phases are fenced by current owner/assignment. Six regressions in `test_mission_review.py`; paused buffering remains intact. |
| F11 | Terminal-task data intents retry forever | Fixed | REVOKED/COMPLETED/FAILED data egress refusal is non-retryable, so normal delivery settlement records BLOCKED instead of committing retries forever. Paused data can still become eligible after explicit resume. Three lifecycle regressions in `test_mission_delivery.py`. |
| F12 | Host binding/control/report caches grow without bound | Deferred to #1492 | Matches Jianyu010's explicit nonblocking runtime-map gap (N16). A lifecycle-aware cache retention redesign is not bundled with the minimum repair. The new review-in-flight map is capped at 64 and removes completed tasks; this does not claim to fix historical caches. |
| F13 | Stale Mission wake aborts unrelated Commander work | Fixed with B6 | Same defect as Jianyu010 B6, not an additional independent fix; includes missing task, revision change, removed/resolved request and held-path races. |

F4's reviewer interpretation is corrected on executable evidence; no review statement is treated
as proof that code must change. This follows the requested preference for Jianyu010 while retaining
the repository's requirement to verify findings independently.

F10's suggestion to keep ACKs open while paused differs from Jianyu010 B5's live-lifecycle and
all-phase fencing requirement. Per the owner's instruction, Jianyu010 takes precedence: a
current-pair RECEIVED ACK is accepted during PAUSING, but a paused/terminal task cannot change
input state. This repair does not reopen failed assignments through an old execution.

The F9 follow-up also checks failure scheduling: a failed or merely recorded review does not
immediately wake its own producer. It remains durable for normal poll/retry scheduling; only an
actually reviewed result signals immediate progress. Two negative callback regressions prevent
an accidental hot loop while retaining the parked-review physical-stop guarantee.

## Jianyu010 merge blockers

| ID | Requested minimum | Disposition | Evidence |
|---|---|---|---|
| B1 | Merge main, resolve seven conflicts, green tier 1 | Completed in prior repair; revalidate this head | Merge `ea45c52c` retained both roster authorization text and `_URL_KINDS`. Current repair runs the full gate again. |
| B2 | Fix F1–F6; answer F7/F8 | Addressed | See individual rows; F4 is regression-proven already correct. F7/F8 are implemented rather than deferred. |
| B3 | Close the entire app-to-protocol door | Fixed | No whitelist/namespace-only patch: the bridge is no longer a doorbell consumer and exposes no recorded-app hook. Apps continue through normal fact ingestion. |
| B4 | A forbidden event pins the route cursor forever | Fixed | Commit an explicit BLOCKED reference and reason without copying its payload; advance the cursor. Next-turn assignment skips blocked entries. `test_scanning_review.py`: ordinary → health → ordinary, only ordinary inputs are delivered and remain usable next turn. |
| B5 | Old epochs mutate logical inputs or RECEIVED assignments | Fixed | Every input phase checks current owner and live lifecycle; assignment receipts also check epoch/dispatch/attempt and current binding. Paused/terminal tasks cannot advance input state. `test_mission_review.py`, updated pause/story regressions. |
| B6 | Stale Mission wake loses unrelated Commander work | Fixed | Snapshot authority before asking; retry if it moves, exclude stale questions and block outstanding requests in the same commit that consumes their wakes. Preserve coalesced user actions and concurrent resolutions, including the held/no-model path. Seven `test_mission_decision_review.py` cases. |
| B7 | Add rollback switch before replacing every dispatch path | Fixed; default off | `PPMA_MISSIONS=on|off`, product default off. Explicit internal peer injection opts in unless explicitly off. Off keeps legacy execution for ordinary dispatches, blocks managed controls/recovery and never replays managed UNKNOWN work. Ten `test_missions_rollout.py` cases include SQLite restart and workspace retention. |
| B8 | Owner accepts ADR-0044 with deviations or hold PR | Accepted by owner | Explicit user decision on 2026-10-26. ADR and index updated; default-off, unknown-resource serialization, egress clearance recheck, Commander tools and live acceptance gaps recorded. Acceptance does not claim implementation completeness. |

## Process and follow-up comments

| ID | Comment | Disposition |
|---|---|---|
| P1 | Sub-PRs lacked OpenCode review; focused protocol/delivery second review | Existing gateway/delivery regressions run; broader second audit deferred to #1492. Not represented as a completed independent audit. |
| P2 | Link `Part of #1492`; make status match rollout and validation | PR description links #1492; current architecture, local contract notes, environment example, testing instructions and a new dated status entry document opt-in rollout. Historical status entries remain historical. |
| P3 | Close #1388 when integration lands | Pending actual merge. Do not close it while this PR remains open. |

## Nonblocking items from the overall review

These retain Jianyu010's explicit #1492 follow-up scope; they are not quietly included in this
repair. The owner accepted that staged design with the deviations recorded in ADR-0044.

| ID | Individual observation | Disposition |
|---|---|---|
| N1 | Commander has no Mission tools | Deferred, #1492; recorded ADR gap. |
| N2 | Out-of-scope route requests are refused rather than escalated | Deferred, #1492. |
| N3 | Decision requests have no complete answer-return channel | Deferred, #1492. B6 only fixes stale-wake correctness. |
| N4 | Reports can drop new facts/references | Deferred, #1492. |
| N5 | `processed` may be accepted without sufficient execution evidence | Deferred, #1492. B5 fixes sender/current-execution fences, not evidence completeness. |
| N6 | `expected_task_revision` is checked almost nowhere | Deferred, #1492. The B6 ask snapshot is not a protocol-wide revision implementation. |
| N7 | Space-wide `unknown-resource` lock serializes tasks | Deferred, #1492; recorded ADR gap. F6 fixes phantom conflicts without weakening unknown-execution exclusion. |
| N8 | No delivery quota or coalescing | Deferred, #1492. |
| N9 | Backlog beyond 1,000 may be lost on revoke | Deferred, #1492. B4 keeps the existing materialization cap. |
| N10 | No heartbeat/suspect inspection cycle | Deferred, #1492. |
| N11 | Resume lacks full clearance/partition revalidation | Deferred, #1492. |
| N12 | Budgeted missions cannot resume | Deferred, #1492. No budget-reset shortcut added. |
| N13 | Permanent five-second polling cost | Partially contained by default-off rollout; enabled-stack idle scheduling remains #1492. |
| N14 | Owner control 409s recorded as `trigger_failed` | Deferred, #1492. Disabled controls are refused before lane submission; other validation paths remain follow-up. |
| N15 | Mismatched control can retry forever | Deferred, #1492. |
| N16 | Unbounded in-memory maps | Deferred, #1492. |
| N17 | Artifact filename comes from model link text | Deferred, #1492. |
| N18 | No Missions GUI | Deferred, #1492. |
| N19 | Oversized implementation modules | Deferred, #1492; no broad refactor bundled with correctness fixes. |
| N20 | Missing direct scanner/operation/settlement tests | Partially addressed: new scanner and unbound-operation tests. General coverage and settlement tests remain #1492. |
| N21 | North-star real-model acceptance not done | Deferred, #1492. No live call or successful trace is claimed. Default-on remains a separate owner rollout decision after green nightly/live evidence. |

## Validation

Each corrected bug has a failing regression before its implementation change. F4's regression
passes on the original implementation. Focused tests, Linux `make check` and the pushed head's
CI results are recorded in the PR description; neither passing static gates nor fake-model
tests establish live acceptance. No failing test is skipped, xfailed or removed to pass the gate.

## Latest architecture review follow-up (A1–A7, PR #1477)

| Item | Resolution |
|---|---|
| B4 residual | BLOCKED is closed for capacity; scanner increments only open inputs and filters eligible assignments before its batch limit. Regressions with 1/70/1001 blocked events failed before the fix and pass after. |
| J / A1 before merge | Eight executable fake nightly reservoir cases, state-source predicates, actual killed-process SQLite restart, and one weekly real-engine entrypoint. Nightly job is included in report/tag needs. Exactly one Use cases declaration is added to the PR. |
| A1 written rollout | ADR lists the nightly set, weekly real ask, measurable default-on criteria, 2026-11-17 review target and 2026-12-01 legacy retirement target with an amendment deadline if blocked. Default remains off. |
| A2 | Freeze additional protocol surface; next increment is Commander tools and a live CI-watching route. Implementation remains #1492. |
| A3 | Authority map added to ARCHITECTURE.md; recovery consistency/consolidation work filed as #1518, assigned Evelynn-V. Not claimed implemented. |
| A4 | One lifecycle state-machine implementation filed as #1519, assigned Evelynn-V. Not folded into this safety/scenario repair. |
| A5 / B7 warning | .env.example and runbook explicitly require reconciliation before off, explain stranded UNKNOWN work and missing general reconcile interface; implementation remains #1492. |
| A6 | Dedicated owner Trigger remains #1492 L; no second reasoning path is introduced. |
| A7 | Integration-branch review/flagged-slice policy remains owner process work in #1492 L. |

The paid weekly case is configured but not run during PR repair. Offline passes do not establish
live acceptance, probation promotion, default-on readiness or release attestation.

## Round-5/6 suggestions (F21 and F22)

| ID | Fix | Evidence |
|---|---|---|
| F21 | Artifact and history completion gates share positive presentation-completion forms, including `林已经完成演示稿` and `演示稿已经完成`. An unrelated completed data check cannot satisfy an unfinished presentation. | Fixture-wording and natural-wording positives failed before the fix; the unrelated-completion negative also failed before it. All acceptance checks now pass offline. |
| F22 | Host retries obey durable Core-owned staged-result failure count and due time. The existing retry ladder paces failed attempts; after three failures automatic model review blocks and the current task exposes a reason. Proposals, artifacts and the same receipt remain retained. | Manual-clock integration covers early polls, 1s/2s due times, three-failure cap, a fresh Host retaining the cap and the same report id. Transient-retry regression advances to the committed due instant; physical stop remains independent of parked model review. |

F12 remains the explicitly deferred lifecycle/cache redesign in #1492. F22 adds no Host cache
and no protocol record type. A supported owner reconciliation interface is still #1492 L/A5;
this patch does not clear blocked records by editing SQLite or claim that capability complete.


## Round-7 suggestions (F23–F27)

| ID | Fix | Evidence |
|---|---|---|
| F23 | Count failures at Core review entry, not Host transport. NOT_READY and retryable receipt refusals preserve the budget. | Repeated synthetic snapshot races and transport refusals leave count zero, then recover to reviewed; actual repeated review exceptions still back off and block after three. |
| F24 | Wake any wired sender after handled work, and bound quiet polling even with an injected peer and no Host. | Regression forces the drain to observe the space marker before the outbox commit; delivery completes without unrelated traffic. Deadline test fails before the fix. |
| F25 | Match Zhou's unfinished data check as one subject/predicate phrase. | Completed Zhou data plus an unrelated unfinished item is rejected; both pending fixture forms pass. |
| F26 | Remove bare `演示稿完成` from shared completion forms. | Artifact and history reject 80% completion and first draft while fixture positives pass. |
| F27 | Parse task records before owner listing; skip unreadable rows without deleting them. | A retained future-schema row previously caused HTTP 500; listing now returns the valid task. |

Merged main's weekly fake job and closed predicate-kind validation alongside the Missions job
and Missions predicate; neither side of those additions was discarded during conflict resolution.
F12 remains deferred to #1492; no live calls or graduation claims are added by these repairs.
