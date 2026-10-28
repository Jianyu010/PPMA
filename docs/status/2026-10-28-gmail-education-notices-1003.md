- 2026-10-28 — **Course mail is reported as a notice, with every deadline it can and cannot
  settle (#1003)**: the read-only Gmail connector now emits `gmail.assignment_notice` for mail that
  names a course (a code such as `CS 101`, or an assignment/homework/problem-set/quiz noun) and a
  deadline, inside the import window it already had (`newer_than:30d`, `gmail.readonly`, no new
  scope and still `tools=[]`). The payload carries the thread's work URI, the course, the task and
  its evidence sentence, and every deadline candidate with the sentence it came from. A date the
  mail does not settle is never invented: a relative expression, a missing year, a clock time
  without a zone, an ambiguous numeric order, `CST`/`IST`/`BST`, `midnight`, no date, or two
  different deadlines are reported as candidates with a `reason` and `due: null`, so PPMA asks the
  user or waits for a later mail. Quoted reply text is dropped and an assignment is keyed by
  thread and task, so a restart, a re-read or a forwarded copy repeats nothing, while a later mail
  that moves the deadline is one `change: "changed"` report carrying `previous_due`. Marketing
  mail (`CATEGORY_PROMOTIONS`/`CATEGORY_SOCIAL`, `List-Unsubscribe`, `Precedence: bulk`) and
  non-course mail report nothing, and a sentence or subject that reads like an instruction is
  never evidence for a task, a course or a date — apps report facts, PPMA decides.
