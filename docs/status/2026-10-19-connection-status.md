- 2026-10-19 — **The connection light reaches Connected (#531)**: the home status counted every
  GUI area, including ones only probed when their ☰ page opens (imports, flow, backup, …), so it
  read "Partly connected" forever. Only checked areas count now: all live is "Connected", any broken
  one "Partly connected"; the model-disconnected suffix and orange light are unchanged.
