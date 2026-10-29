- 2026-10-24 — **PPMA deletes the local model it downloaded, and only that one (#773 §8.2, D12
  D15)**: disconnecting the local engine freed the binding and the process but left the bytes, so a
  model PPMA had pulled stayed on disk forever with nothing able to name it. `DELETE
  /_local/routing/local/model` now removes it, and it can do so only for a model PPMA demonstrably
  fetched: the newest install that finished ready, with a record saying the pinned bytes were
  **not** already in the store when that install asked for them. That flag is written before the
  pull, since afterwards the store holds the model either way; a record from before the flag, or a
  runtime that would not list its models at that moment, keeps `null`, which is read exactly like
  "someone else's" and never as permission (D12). A model the owner already had, even at the
  identical digest, is refused with the sentence naming it as theirs. Three ordered refusals keep
  the destructive step from surprising anyone: an install still walking is refused rather than
  cancelled, because that download is the owner's work; nothing installed is an answer, not a
  crash; and a foreign model is named as not PPMA's to delete. The write order is what makes a
  failure safe — the binding is released under the routing lock before the daemon is asked, and a
  refusal leaves routing untouched with a message saying nothing was removed. A reply that started
  before the release keeps streaming: the router counts the local sends in flight, and the delete
  waits for them, bounded by the same 30 seconds a reply has in total, then reports a send that
  outlived its own bound rather than deleting the model out from under it (D15). Shared blobs
  survive by the daemon's own accounting (`/api/delete` drops the manifest and only the blobs no
  other manifest references). The record then moves to
  `removed` and the engine stops only after the bytes are gone, so an uninstall that failed can
  never leave the card claiming freed space; the API engine, its key and its model are untouched,
  leaving the owner on API-only routing with their settings intact. Two fixes came with it: the
  adapter had required a JSON body from `/api/delete`, which answers a real success with HTTP 200
  and no body at all, so every successful delete was being reported as a failure; and the card now
  shows what deleting would free before it is deleted. Checked against the daemon this machine
  runs: on the owner's own `llama3.2:3b` the route refused with origin `true` and left the store
  byte-identical, and a probe tag created with `ollama cp` from that model was deleted for real —
  the probe manifest gone, the source digest unchanged, every other model untouched. Not covered:
  the view names only the newest ready install, so models an earlier PPMA install pulled are still
  on disk and are not offered for deletion.
