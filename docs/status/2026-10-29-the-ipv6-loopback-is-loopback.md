- 2026-10-29 — **The IPv6 loopback is loopback when PPMA manages a runtime (#2024)**:
  `local/process_host.py` accepted only `127.0.0.1` and `localhost`, so an owner whose daemon serves
  `[::1]:11434` was told "a managed runtime serves loopback, not '::1'" — an address that is the
  loopback — while every other module that decides this (`ollama_runtime`, `local/resources`,
  `bootstrap.engine_runtime`, `api.engine_settings`) already accepted `::1`. PPMA could attach to
  and read that runtime but never start or stop it. The allowlist now holds both loopbacks, and
  `OLLAMA_HOST` is spelled with the brackets the runtime parses (`[::1]:11434`), the form
  `local/resources` already used, so an unbracketed `::1:11434` cannot be handed on. The
  non-loopback test no longer lists `[::1]`; a positive case pins the accepted spelling instead.
