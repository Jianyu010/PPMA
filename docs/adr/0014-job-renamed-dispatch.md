# ADR-0014: "Job" is renamed "dispatch"

- Status: Accepted
- Date: 2026-10-09

## Context
"Job" was PPMA's name for a bounded agent run (ADR-0009). The word is too broad. It reads as any
unit of work, and it collides with CI jobs.

## Decision
- A **dispatch** is PPMA sending a goal-oriented agent off to close a loop on its own, within a
  bounded envelope (goal, scope, budget, stop conditions). It reports back a result, which is a
  proposal until the Epistemic Core accepts it.
- It differs from a **command**. A command targets one app tool, has one effect, executes at most
  once and gets a `command.outcome`. A dispatch targets an agent and has an open goal.
- The rename applies everywhere, including the wire, because no contract version has been
  released:

  | From | To |
  |---|---|
  | `/jobs`, `{job_id}` | `/dispatches`, `{dispatch_id}` |
  | `JobView`, `JobStatus`, `JobList` | `DispatchView`, `DispatchStatus`, `DispatchList` |
  | `ppma.job_updated` | `ppma.dispatch_updated` |
  | `START_JOB` | `DISPATCH` |
  | `JobResultTrigger` | `DispatchResultTrigger` |
  | job envelope | dispatch envelope |
  | `jobs` lane | `dispatches` lane |

- `ppma.agents` keeps its name: agents are what get dispatched.

## Consequences
- Earlier ADRs and plans keep the word "job" as historical text. Read it as "dispatch".
- After the first `contracts-v*` release, a rename like this would be breaking (AGENTS.md §6).
