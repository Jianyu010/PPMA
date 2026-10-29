- 2026-10-25 — **A window is not the room the engine leaves a prompt (#773)**: the local router held
  an ask against the window the daemon said it had loaded, which is not the number that engine
  enforces — measured on 2026-10-25 with `qwen3:0.6b`, `qwen2.5:3b` and `llama3.2:3b`, a 4096 window
  evaluated 2050 prompt tokens and an 8192 window 4098, cutting everything above to half plus two
  and answering the remainder as if nothing had been lost. The install now measures that room with
  one synthetic prompt far larger than the window and records it beside `window_measured`, and the
  router holds the ask against the room, so a prompt the engine would have halved goes to the API
  whole instead (§20 R13, no trimming and no dropped label). The probe carries no `num_ctx` on
  purpose: a window asked for by the probe is a window PPMA created for its own measurement, and
  what the router needs is the room a real ask gets — measured, a daemon reloads at its own default
  when the next ask carries no options anyway, which is why `/api/ps` alone could not answer this.
  The cost is real: on a daemon at its 4K default, an ask between 2050 and 4096 tokens now goes to
  the API rather than being cut, and the room rises with the window, so pinning `num_ctx` when PPMA
  starts the runtime is what makes the local leg handle bigger asks — still open. A room is a fact
  about one load: an owner who restarts the daemon with a different `OLLAMA_CONTEXT_LENGTH` leaves a
  stale number, which the view bounds by the window it has established rather than trusting alone.
