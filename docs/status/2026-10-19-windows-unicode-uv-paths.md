- 2026-10-19 — **Windows installation handles Unicode profile paths (#823)**: uv tool paths are
  captured as UTF-8 before PowerShell uses them, avoiding mojibake under Windows PowerShell 5.1.
