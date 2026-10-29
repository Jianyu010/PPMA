- 2026-10-29 — **An assignment deadline is planned into one confirmed study block (#1946)**: a
  `gmail.assignment_notice` with a settled `due.at` is now read by a deterministic planner in the
  Core, with no model and no new connector work. It asks the connected `gcal` for one bounded
  availability read — starting at the later of now plus 30 minutes and the deadline's own seven-day
  horizon, ending at the deadline, never longer than fourteen days — and turns the answer into one
  60-minute block in the first free window that ends before the deadline; the busy windows the read
  reported are named in the proposal's reason. The write is an ordinary `gcal.add_block` at a
  fixed, already-calibrated confidence of 0.4, below the connector's own 0.5 threshold, so the
  proposal always goes through the calendar's confirmation and a decline writes nothing; a
  calibrated value is never learned, so a run of acceptances cannot make such a block automatic.
  Once the calendar reports the created event's id, the plan keeps it, so a later deadline change
  is proposed as a `gcal.move_block` of that block and never as a second one — no event PPMA did
  not create is ever moved or deleted. A deadline the mail does not settle (`due: null` with any
  `ambiguous.reason`) produces no read and no block: it becomes one explainable "waiting on the
  date" state carrying the reason, and a repeat of the same unresolved report records nothing new.
  A read that failed or was unreadable settles as `no_proposal` with an hour's cooldown before the
  same deadline's next report may read again; a read that answered and found no free window is
  not repeated on the same notice, and a proposal that failed or expired may be proposed again
  after the same cooldown, while a declined one stands. One proposal is outstanding at a time: a
  deadline that moves while the create is still awaiting an answer is kept on the plan as its
  pending report and planned as soon as that answer lands, so the change is deferred and not
  dropped, and a later report that only restates a deadline the plan already holds never
  displaces it, while a mail that settles the date again supersedes a deferred unresolved one;
  the slot a proposal names is stored beside the block the calendar already holds,
  and only a landed write moves it. A write the calendar executes without reporting the event id
  is kept as the plan's unconfirmed block — it can no longer be moved by id, so no second block
  is ever proposed beside it. The plan of one assignment lives at `planner/deadline/<key>`,
  keyed by thread and task, so a restated notice, a replay, a read that is already out and a
  restart all converge on the one plan and one block rather than issuing a second read or a
  second command.
