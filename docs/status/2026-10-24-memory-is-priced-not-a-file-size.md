- 2026-10-24 — **A local model's memory is now priced at the window it would run, not read off
  its file (#773 §8.3, §20 D05)**: a card that said "the publisher suggests 9 GB" could not answer
  the case D05 names — a small download whose cache at a wide window is what actually fails — so a
  2 GB file at a 131072-token window read as cheaper than a 4.9 GB one that would fit. The estimate
  is now `weights + KV(context × slots) + runtime/scratch + one slot's scratch`
  (`hyper_agent/ports/local_peak.py`, `peak@1`), with the per-token cost coming from each model's
  own attention geometry: 112 KiB for llama3.2:3b (28 layers, 8 kv heads, 128+128) read from its
  GGUF metadata on this machine, 144 KiB for the two qwen3 entries from their published config.
  The window is the build's own 8192-token trial and one slot — PPMA sets no parallel-slot
  variable, so the figure is a floor for a daemon the owner runs, never a measurement of it. A
  candidate's requirement is the larger of that peak and the publisher's figure, so arithmetic may
  raise a published requirement and never lower it, and a model whose geometry PPMA does not know
  keeps the publisher's sentence instead of a guessed one. Choosing or installing a window whose
  cache does not fit is refused before the download with the tokens, the need and the allowance
  named (`llama3.2:3b` at 131072 asks 16.6 GB where this machine allows 12.8), and the install card
  says "needs about 3.5 GB of memory at 8192 tokens" instead of a download size. Still a floor:
  no pressure test ran, so a real peak on this machine is unmeasured (§20 D05 stays a claim).
  Part of #773.
