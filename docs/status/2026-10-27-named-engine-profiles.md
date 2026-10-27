- 2026-10-27 — **Settings keeps several named API connections per install (#1464)**: Configure your
  model saves a name, base URL, model and key per OpenAI-compatible endpoint, each connection with
  its own keychain entry, and only "Use this connection" switches a slot — a save never activates.
  What a slot runs is read back from the server (`EngineView.profile_id`, `profile_name`,
  `profile_outdated`), the slot's own key becomes a copy of that connection's key so later probes
  still work, and a connection another slot runs cannot be deleted (409 naming the slots).
  Renames, deletes, idempotent retries and a restart keep their result; `engines.json` gains
  `connection_profiles`, `active_profiles` and `slot_revisions`, which every save path preserves.
  The rules are in `docs/specs/hyperagent-runtime-settings.md`, §"Saved connections".
