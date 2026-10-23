- 2026-10-24 — **A local engine attached at its daemon root is now reached, not reported broken
  (#773 §8.4)**: `attach_install` records Ollama's natural spelling — `http://127.0.0.1:11434`,
  the root its own docs and `/api/*` use — while both consumers of that binding assumed an
  already-mounted OpenAI base and asked for `/models` and `/chat/completions` at the root. Measured
  against a real daemon, both answer 404 while `/v1/models` and `/v1/chat/completions` answer 200,
  so the install-then-attach flow produced a binding whose check said `failing` and whose routed
  turn failed the local leg and switched away. One rule now decides the address for both callers:
  an empty path is read as the runtime's root and gains `/v1`, a URL that names a path is left
  alone, and the binding keeps the spelling the owner gave, so the card shows the address PPMA was
  pointed at. The probe also distinguishes four states instead of collapsing them, each naming the
  endpoint it asked: nothing answered, something answered and refused (`answered HTTP 404, not a
  model list` — an occupied port, D11), something answered with no model list, or the model is
  absent. Walked on a throwaway server against the real daemon: a bare-root attach, the check
  reporting `works`, then one routed turn answered by the local model with
  `first_local 1, answered_local 1, switched 0`. The same rule settles the attach guard: it now
  compares the two endpoints where the client speaks, so attaching the daemon root after the owner
  connected its `/v1` mount is one service being kept, not a second one to disconnect. Eight new
  tests (twelve cases) serve the four states and both spellings from a loopback stand-in, and
  assert the routed client is built on the same address the probe asks.
