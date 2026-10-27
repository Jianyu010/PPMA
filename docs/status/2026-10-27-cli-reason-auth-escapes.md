- 2026-10-27 — **A CLI failure reason loses a whole Authorization value and every terminal
  escape (#1362, #1363)**: `safe_reason` now redacts an Authorization header's value up to the
  end of its line, an enclosing quote or the next `Name:` header, so every parameter of an OAuth,
  Signature, Digest or AWS4 header is gone; only a known scheme name is kept, so a bare value with
  spaces keeps no word. An OSC title ended by C1 ST (0x9C) no longer swallows the error after it,
  and nF/Fp/Fs escapes such as `ESC c`, `ESC 7` and `ESC ( B` leave no second byte behind.
