- 2026-10-27 — **Obsidian vaults are selected from PPMA after linking (#1702)**: the connector
  keeps its selected vaults as a saved list in its data dir (`config.json`), which `--vault` adds
  to, and serves `GET/POST /_ppma/folders` and `/_ppma/folders/remove` behind the pairing guard
  with label *Vaults*, in the Git connector's shape (#663), so PPMA's app card and bridge relay
  work unchanged. An added vault is validated as `--vault` is (exists, canonical, not a duplicate,
  under `--max-files`) and scanned from the next poll; a removed one emits nothing more; with
  `--allow-writes` the manifest is re-sent so the write tools name the vaults selected now (#1691;
  `AppRuntime.replace_manifest`/`register` and `NativePairing.update_manifest` in the App SDK).
  The macOS login item names no vault any more (`--login on` needs no `--vault` once vaults are
  saved; `--login refresh` moves a #1686 agent's vaults into the list). `--allow-writes` stays a
  start flag; vault selection stays explicit.
