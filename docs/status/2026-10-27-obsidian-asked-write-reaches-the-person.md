- 2026-10-27 — **An asked Obsidian write now reaches the person (ADR-0045)**: The connector
  answers asked commands instead of parking them. `Connector.confirm_pending()` shows each
  `pending_confirmations()` entry through the app's asker (Allow applies it, Don't allow refuses
  it, Ask me later re-asks in ten minutes, no answer is retried, expiry drops it) and `confirm_loop`
  runs it beside the scan loop; `main.build` gives the runtime `can_ask=False` when no dialog
  surface exists (desktop app not running, or the new `--no-dialogs` flag), so a write that needs
  approval is refused at once — `detail="confirmation required, but this app cannot ask the
  user"` — rather than sitting `asking` until its deadline. The owner-reported incident was exactly
  that: an `obsidian.update_note` at wire confidence 0.675 against the 0.85 irreversible-update
  seed went `asking` with no outcome and no note change, while the one PPMA window answered the
  Core's own `ui.ask` instead. The version guard is unchanged and still refuses a concurrent edit;
  five tests cover allow, don't-allow, edit-during-the-ask, the live 0.675-versus-0.85 case and the
  no-dialogs refusal.
