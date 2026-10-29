- 2026-10-29 — **A mail assignment keeps one surface entry (#1279)**: `gmail.assignment_notice`
  now carries the assignment's own id — the connector's stored key for one thread and one task
  (#1003) — so the Core attaches an app handle (ADR-0046 point 2) to the entry the report landed
  on. A later notice of the same assignment, a moved deadline for instance, then takes the Core's
  existing update path (`replace` for a situation, #697) instead of adding a second entry, so the
  surface keeps one line per assignment instead of one per state of it. The id is the stored key
  rather than a fresh hash, so a reply that rewords the task keeps folding onto the assignment the
  connector already reports. The fold stays per assignment, not per thread: two tasks in one
  thread remain two items, and a thread's messages that read as coursework are still reported once
  per task. The payload schema is the connector's own, so no `contracts/` change; `gmail.message_received`
  and the local Git events name no item and are unchanged.
- 2026-10-29 — **Two numbered tasks of one kind now stay two assignments (#1279 review F1)**: the
  connector used to treat a notice as extending a stored task when the two subjects' words
  overlapped by half, so "CS 101 Problem Set 3" and "CS 101 Problem Set 4" in one thread folded
  onto one assignment and the second deadline replaced the first's entry. A stored task now extends
  the notice only when one subject's words contain the other's and what the longer one adds carries
  no number, so a reply that adds a modifier still folds and two numbered tasks keep two ids and two
  entries.
- 2026-10-29 — **A reply that drops the course prefix still folds (#1279 review F2)**: the stricter
  rule above also rejected a notice whose words only *drop* a number, so "CS 101 Problem Set 3"
  followed by "Problem Set 3" in one thread gave one assignment two ids and two entries. A number
  one side adds now tells tasks apart only when the two subjects share no number at all: "CS 101
  Problem Set 3" and "Problem Set 3" share `3`, so the added `101` names the course, while "CS 101
  Problem Set 3" and "CS 101 Problem Set 4" share no number and stay two.
- 2026-10-29 — **The course is taken out before the match (#1279 review F3)**: the shared-number
  rule above could not tell a course number from a task number, so "CS 101 Quiz" followed by "CS 101
  Quiz 2" in one thread folded, and the second deadline replaced the first assignment's entry. Both
  slugs now lose their course's words first (`_task_words`), so the course never decides a fold and
  a task that adds its own number is a second assignment.
- 2026-10-29 — **Taking the course out never folds across courses (#1279 review F4)**: with the
  course gone from both slugs, two courses' tasks that share a task name reduced to the same words,
  so "CS 101 Problem Set 3" followed by "MATH 2140 Problem Set 3" in one thread folded onto one
  assignment and the second deadline replaced the first's entry. When both notices name a course
  and the two differ, nothing folds; a side that names no course still folds on the task's words
  alone.
- 2026-10-29 — **A course-less reply keeps the course the fold reads (#1279 review F5)**: the guard
  above read the stored payload's course, and a reminder reply that named the task alone ("Re:
  Problem Set 3") rewrote that payload with `course: null`, so a later task of another course in the
  same thread folded onto the first assignment again. A mail that names no course now keeps the one
  the thread's assignment was first reported with (`_keeps_identity`), so the guard stays armed.
- 2026-10-29 — **A course-less restatement reports nothing (#1279 review F6)**: keeping the course
  alone left the task text shortened to the reply's "Problem Set 3", which differed from the stored
  task, so a reminder that moved nothing was still reported as a change and rewrote the entry's
  task. When a mail's task words, with the course out, are the stored ones, the assignment keeps
  the task and its evidence text it already has, so the mail takes the restatement path and emits
  nothing.
