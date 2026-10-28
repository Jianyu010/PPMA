- 2026-10-28 — **Course mail is reported as a notice, with every deadline it can and cannot
  settle (#1003)**: the read-only Gmail connector now emits `gmail.assignment_notice` for mail that
  names a course (a code such as `CS 101`, or an assignment/homework/problem-set/quiz noun) and a
  deadline, inside the import window it already had (`newer_than:30d`, `gmail.readonly`, no new
  scope and still `tools=[]`). The payload carries the thread's work URI, the course, the task and
  its evidence sentence, and every deadline candidate with the sentence it came from, the days it
  can name and the time of day it wrote, when it wrote one. A date the mail does not settle is
  never invented: a relative expression, a missing year, a clock time without a zone, an ambiguous
  numeric order, `CST`/`IST`/`BST`, `midnight`, no date, two different deadlines, an unresolved
  statement naming another day than the one the mail also states, or one naming a clock it never
  turns into an instant are reported as candidates with a `reason` and `due: null`, so PPMA asks
  the user or waits for a later mail. A reply that writes the move as "from <old date> to <new
  date>" dates the deadline the new day, never the day it left; a target it writes as prose is
  reported as unresolved, another date later in the sentence is not that target, a range elsewhere
  in the sentence is not read as the move, filler in front of the target only introduces it, a
  hedged target ("to after December 10") is not an exact one, and a move whose target cannot be
  read settles nothing at all. A movement written after the old date ("the November 3 deadline was
  moved to December 10", "the November 3 deadline for Problem Set 3 has been moved to December 10",
  "the November 3 deadline, however, has been moved") is read the same way, but only while it
  stays in that date's clause: after a "; " or a ", but/the " that introduces another subject,
  "…, but the final exam was moved to December 10" and "…; office hours run from 2:00 to 3:00" move
  another event and leave the deadline where it is, unless the clause names the task the mail
  already named — anywhere before the date, or in the subject ("The deadline is November 3, but the
  problem set was moved to December 10" under "Problem Set 3"). It has to be that task, number and
  all however the number is written (`Problem Set 4`, `Problem Set #4`, `Problem Set No. 4`), and
  a whole task word, so a move of Problem Set 4 is never this Problem Set 3 deadline and
  "paperwork" or "projected" is never a paper or a project. That task must be the clause's
  subject, not a mention or a modifier — "a review session for Problem Set 3 was moved to December
  10" moves the session, and so do "Problem Set 3's review session" and "the Problem Set 3 review
  session", because what follows the task there is another noun, not its own verb — and a
  determiner does not hide it ("this problem set", "our problem set"), nor does a modifier
  between that task and the deadline noun or a modal verb after it ("the problem set's final
  deadline", "the problem set must be moved"): what follows the task may be a short run of
  modifiers and still be the deadline's only while it ends in the deadline noun itself, so "the
  problem set final deadline" moves the deadline while "the problem set final review session"
  remains the session's. A clock after a
  semicolon is that clause's clock, not the deadline's; `Nov. 3` or `Problem Set No. 3` keep the
  date the period would otherwise cut off, while `etc.` and `vs.` still end a statement. "Due to"
  gives a reason, not a deadline.
  A statement that can only name the day already settled is that day restated, not a move. Quoted
  reply text is dropped and an assignment is keyed by thread and task, so a restart, a re-read, a
  forwarded copy or a reminder repeats nothing — even one that names only the day, and even when
  the deadline it repeats was never settled — while a later mail that moves the deadline, settled
  or not, is one `change: "changed"` report carrying `previous_due`. A snapshot lists newer mail
  first, so a mail older than the state already stored never overwrites it: it may fill in a day
  the newer mail left open, but never the instant a newer move or clock correction superseded.
  Marketing mail (`CATEGORY_PROMOTIONS`/`CATEGORY_SOCIAL`, `List-Unsubscribe`, `Precedence: bulk`)
  and non-course mail report nothing, and a sentence or subject that reads like an instruction is
  never evidence for a task, a course or a date — apps report facts, PPMA decides.
