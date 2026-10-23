- 2026-10-24 — **PPMA can start a local runtime it owns, and can only stop that one (#773 §8.4,
  D11, D12)**: `starting` was a health check on a service the owner already ran, so an install could
  prepare and download a model and then have nothing to attach it to. It now asks the endpoint for
  its version, reuses whatever answers, and only when nothing answers starts `<runtime> serve` on the
  loopback endpoint PPMA is already configured for — so a port held by another service is never
  launched over, and a host without a launcher records one sentence instead of waiting for a service
  that will never come. The launch is an argv list handed to `exec` (never a shell, D16), detached in
  its own session with no inherited descriptor, its output appended to `local-runtime.log` beside the
  install records, and `OLLAMA_HOST` naming the address and port; the model store is left to the
  daemon's default, so the owner's existing downloads are shared and nothing is duplicated or
  deleted (D12). The process is recorded on the job before the health wait, because it exists from
  the moment it starts: a launch that never answers still leaves a runtime behind and the record
  names its pid. Ownership is then a claim the host can check rather than a flag: a pid is reused by
  the operating system, so the handle keeps the launch command's name and the host re-reads that
  process's own command line, answering "not mine" when it cannot read it. `DELETE
  /_local/routing/local` forgets the binding first, so no send can reach the endpoint once it
  returns, and only then asks that one process to exit — `SIGTERM` and a bounded five-second wait,
  never `SIGKILL`, so a runtime that ignores the ask is reported as still running rather than forced.
  An instance the owner runs, and one attached from elsewhere, has no handle and is never stopped;
  detaching stops a service and deletes no model files. What is still missing is a way back: the
  card can start a runtime only while an install walks `starting`, so after a detach the model is on
  disk and nothing offers to start that runtime again — the next slice adds "start it again" from
  the install record, and until then re-attaching expects a service the owner started. Checked on
  this machine on a spare port, so the daemon the owner runs was never touched: the launch answered
  in 0.22 s, `SIGTERM` ended it in 0.01 s, the port was dead afterwards, `11434` answered before and
  after, and the daemon's own log named `OLLAMA_HOST:127.0.0.1:11500` and the owner's
  `OLLAMA_MODELS` store. A handle whose pid belonged to another program answered `running: false`,
  so `stop` refused it.
