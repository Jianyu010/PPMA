- 2026-10-24 — **A CLI failure reason is plain text with every Authorization value hidden (#1353,
  #1355)**: `safe_reason` in `hyper_agent/adapters/agents/_reason.py` strips ANSI CSI/OSC escapes
  and C0/DEL/C1 control characters, so a line that is only a colour reset is skipped and
  `stderr_reason` takes the line above; an `Authorization` header of any scheme (`token`,
  `Digest`, `Bearer`, …, or a bare value) keeps its scheme and loses its value.
