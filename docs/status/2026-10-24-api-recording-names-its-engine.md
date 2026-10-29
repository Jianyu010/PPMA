- 2026-10-24 — **An API recording names the engine that gave it (#773 §20 A01)**: the local leg
  has filed its takes under its own namespace since A01's first half, but the API leg kept the
  plain request key, which names no engine at all — a take recorded from an `openai` main replayed
  without complaint as a `claude-code` main's answer, and those two answer the same free-form
  question very differently, so a replay could hand one engine's words to another.
  `api_request_key()` now names the adapter, the model, the endpoint and the policy version beside
  the request, and `_api_leg()` passes it per ask, read from the same view the settings surface
  shows the owner, so re-pointing the main slot starts a new namespace. The dial is in neither key:
  sliding the preference is not a change of engine. An install that hands no cassette in still gets
  the plain agent and the plain key, so the feature-off path is unchanged. Part of #773.
