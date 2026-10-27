- 2026-10-27 — **An issue's description reaches a delegation (#862)**: `code.issue_status`
  (effect `none`) reads an issue's title, description, state, labels and assignees by its work URI
  or repo and number. The `code` sensor reports an item's title and comments but never its
  description, so a mission dispatched on an issue had no way to learn what it asks for; the
  description is cut at 8000 characters and marked `truncated`, a pull request's number is
  refused, and the tool writes nothing.
