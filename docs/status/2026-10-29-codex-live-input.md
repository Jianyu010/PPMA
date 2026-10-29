- 2026-10-29 — **A mission on Codex takes an input while it runs (#279)**: codex's
  one-shot `exec` takes one prompt and exits, so a codex mission ask that carries a live-input
  mailbox now runs the engine's own app server instead (`codex app-server --listen stdio://`,
  measured on Codex 0.135.0): it opens an ephemeral thread, starts one turn with the rendered
  prompt, and writes each input the Core authorizes as `turn/steer` on that turn, naming the turn
  in `expectedTurnId` — the server refuses a steer into a turn that already ended, so input the
  model cannot run is never reported as one it ran. The answer is the turn's newest message,
  except that a message the server marks as `commentary` — preamble the turn may still add to —
  only counts when nothing else was said, and an error notification the server says it will retry
  is not the turn's failure. The mailbox ends with `turn/completed`, the
  last moment the session could still have taken input, and not with the child being reaped; a
  steer the server refuses ends the session with the answer the turn already gave. A failed
  session is retried with the input the failed one had taken, while a re-ask of a shape failure
  replays nothing. Server requests this client does not implement — approval prompts — are
  answered as errors, because a mission approves nothing on its own (invariant 4). The roster now
  declares the mailbox for codex dispatches as well as Claude Code's. opencode keeps declaring
  nothing: its CLI is one-shot, and 1.2.27's server has one injection point, `POST
  /session/{id}/prompt_async`, which returns as soon as the prompt is queued and never says
  whether the running turn saw it — a delivery the mailbox reports as taken has to be one the
  engine actually took (ADR-0044 §6.2) — so its dispatch refuses the input and the Core keeps it
  pending for the mission's next turn. The transport is tested against a stand-in app server
  speaking the same stdio protocol, so no test starts the real CLI.
