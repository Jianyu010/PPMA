- 2026-11-01 — **A withheld publication is activated from the command line (#2229)**: `ppma
  deliveries` lists this install's deliveries newest first — id, standing (`pending`, `promoted`,
  `failed`, `skipped`, or the delivery's own state when nothing was withheld), target and title —
  and closes with how many wait and the command that activates one; `ppma promote <delivery>`
  sends the owner route `POST /_local/deliveries/{id}/promote` once and prints the URL that is
  now active, reporting a target's refusal with its reason and exiting 1. Both go through
  `api/owner_client.OwnerClient`, a client of the running server's owner routes that never routes
  a loopback request through an environment proxy, refuses to send the owner token in the clear
  to anything but this machine's loopback (a remote `--server` must be `https`), tells a slow
  server apart from an absent one, folds control characters out of every title and target it
  prints, and parses every answer into `core.delivery.DeliveryRecord`, so version skew is
  reported rather than half-shown; the owner token comes from `PPMA_OWNER_TOKEN` or
  `~/.config/ppma/setup-token`, never an argument, and `--server`, `--space`, `--timeout` and
  `--json` cover scripting. Activation stays the server's job — it owns the data directory and
  the wired target adapters (ADR-0053).
