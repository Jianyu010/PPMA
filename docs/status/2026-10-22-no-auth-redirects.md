- 2026-10-22 — **HyperAgent completion redirects are refused (#1062)**: the standard-library
  OpenAI-compatible HTTP POST transport no longer follows any 3xx redirect, preventing a provider
  endpoint from forwarding a stored API key or request body to another URL. Offline tests cover
  cross-origin host/port, TLS downgrade, same-origin redirects, and direct completion responses.
