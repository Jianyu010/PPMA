- 2026-10-29 — **The local wait is the owner's own figure and the API leg keeps its own bound
  (#1767)**: Handoff §8.3.3 forbids the fixed 25-second API fallback, an added fixed reply cap, and
  the reading that treats the local stage's spend as a reason the API must finish inside 120 or 300
  seconds. The mechanism behind that arithmetic was the runtime's own stamp:
  `Runtime._stream_converse` computed one absolute deadline (arrival + the old
  `INTERACTIVE_REPLY_SECONDS`) when it accepted a converse turn, carried it on `UserMessageTrigger`,
  and every ask of the reply inherited it, so `LocalRouterAgent` could only divide a single number
  between the two legs — `FIRST_SLICE_SECONDS = 90` for local and `BACKUP_SLICE_SECONDS = 25` for
  the API. Both constants and the runtime stamp are gone. `deadline` now means a caller's business
  deadline (a dispatch's run deadline, an explicit budget) and a converse turn carries `None`, which
  keeps binding because two separate figures replace the one: `local_wait(request, settings)` gives
  the local leg the owner's `interactive_deadline_seconds` (120 s) or
  `local_background_deadline_seconds` (300 s when unset) clamped by `budget.max_seconds` and any
  caller deadline, `attempt_window(seconds)` takes the 5 s finalization reserve out of that, and the
  API leg is sent with the caller's own instant or with none of the router's making, so its engine
  allowance decides. A caller's real deadline still covers both legs and a spent one still starts no
  send, which is what §8.3.3 keeps. A29's two halves are now pinned in
  `tests/hyper_agent/adapters/agents/test_local_router.py`:
  `test_a_reply_is_not_cut_at_the_old_fixed_total` runs a 175-second reply on a fake clock (115 s
  local, then 60 s API) with no caller deadline and asserts the API ask carries no stamped deadline,
  and `test_a_cancel_still_ends_an_api_wait_that_has_no_deadline` shows cancellation is what ends an
  unbounded API wait and that nothing is published. The removed stamp also took three rewrite sites
  with it: `UserMessageTrigger.deadline`, `Asks.text(deadline=)` and the runtime's own comment now
  say what the field means rather than what the total used to be.
  `docs/specs/hyperagent-runtime-settings.md` replaces its "One reply, one bound" section with the
  per-leg rule, and ADR-0052 gains Amendment 4, which records that Amendment 3's deferred
  slice-arithmetic change landed. The status entry that recorded A29 as "blocked by a configuration
  ceiling" is superseded by mechanism rather than by configuration: the API leg is no longer
  measured against `interactive_deadline_seconds` at all, so a wait past 120 s is not a setting the
  schema refuses.
