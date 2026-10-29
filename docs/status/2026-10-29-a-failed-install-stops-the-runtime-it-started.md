- 2026-10-29 — **An install that ends without a model stops the runtime it started (#1767)**:
  `starting` launches a runtime only when nothing answers on the endpoint, and records the process
  before the health wait so a stop can name it (D12). Nothing ended it when the install itself
  failed or was cancelled: detached and delete are the only other stop paths and both need a
  binding or a ready model, which such a job has neither of, so a launch that never answered, a
  model the daemon would not hold, a benchmark ending `unsuitable`, or a cancel during the walk
  left an `ollama serve` process PPMA started running with no action in the card to stop it. The
  runner now settles the job on the way out: a failed or cancelled record that still owns a
  `managed` handle has that process stopped — only when the host proves it is the one PPMA
  launched — and the handle dropped, since a pid outlives its process (D11). A job that reused a
  service already answering carries no handle and stops nothing, so the owner's own daemon is
  never touched. Four cases pin it in `tests/runtime/test_local_install_runner.py`; the three that
  end an install without a model are red before the change, and the fourth holds the one it must
  not stop.
