# ADR-0009: One Deliberation core; queues are Runtime lanes

- Status: Accepted; amended by ADR-0026 (the single entry point is `EpistemicCore.handle`) (2026-10-16)
- Date: 2026-10-08

## Context
User questions (converse) and PPMA's self-posed questions (event handling) need the same
reasoning machinery but different delivery: one has a user waiting, the other does not.

## Decision
- `epistemic.Deliberation.run(trigger, profile)` is the single reasoning entry point. It does not
  know who called it or which queue it came from.
- `Trigger` = UserMessage | Event | Timer | JobResult. `Profile` = latency budget, model routing,
  cost cap, streaming.
- Runtime owns lanes (`interactive`, `background`, `jobs`), each with its own concurrency and
  default profile. New kinds of work add a lane/profile, not a new reasoning path.
- The north API keeps two entrances (converse, messages) because delivery semantics differ.

## Consequences
- Converse turns are also logged as ledger events, so memory learns from chat.
