- 2026-10-26 — **Obsidian can write only when the owner opts in (#1521)**: `--allow-writes`
  exposes bounded create/update tools while the default stays read-only; writes remain inside
  selected vaults, refuse stale or unsafe paths and flow back as causally linked events. Windows
  scans also accept stable files when `DirEntry.stat()` omits the identity that `Path.stat()` has.
