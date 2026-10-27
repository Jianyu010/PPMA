- 2026-10-27 — **Disconnect follow-ups (#1350)**: System-1 has its own confirmed **Forget
  System-1's saved settings** while it is off; a Forget clears its flag on success, so the next
  Save sends no `forget`; a Disconnect keeps the slot's dispatch check-in (a Forget or a CLI
  backend drops it); and a plain pre-#936 key whose rewrite the keychain refused survives a
  same-process reconnect to the URL the next load would bind it to.
