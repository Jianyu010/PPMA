- 2026-10-21 — **The inbox's space rule neither misdirects nor hides a reason (#646)**: in a
  space the inbox does not read, the TOOLS note sends a `ui.*` its app does not take to an app
  that takes it (never to the absent inbox), a command to the inbox there reports its type or
  payload problem first with the space note appended, and `space` is a required argument of
  `check_command`, `render_tools` and `validate_op`, so no caller silently skips the check.
