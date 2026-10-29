- 2026-10-29 — **A local root and the main slot's `/v1` mount are recognised as one engine
  (#2022)**: `_shares_engine_with_main` compared the two stored base URLs as raw strings, so a
  local binding recorded at the daemon's root (`http://127.0.0.1:11434`, the spelling Ollama
  documents and this build's attach flow writes) and an `openai` main slot naming that daemon's
  OpenAI-shaped mount (`…:11434/v1`) looked like two targets. The settings card then promised a
  real fallback where the two roles were the same server — the overlap E05 exists to warn about.
  Both sides are compared where they are spoken to (`_local_client_url`), which already knows that
  a bare root means the runtime's root whose API is one segment down, so the mount and the root
  compare equal while a different path (a proxy prefix) still does not.
