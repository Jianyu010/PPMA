- 2026-10-29 — **A managed runtime is proved by its launch, not by its name (#773)**: the
  ownership check compared the basename of one `ps` field with the command PPMA launched, so any
  process called `ollama` at a reused pid passed — including the owner's own `ollama serve`, which
  is byte for byte the launch PPMA makes, and which PPMA would then have sent `SIGTERM` to. A
  handle now records the argv it launched, and the host believes it only when the running process
  is the same program running the same arguments (never a name alone) *and* reports a start time
  no later than the recorded one, within the two seconds `ps` truncates its stamp to; a reused
  pid always began later, so it is refused. `ps` is asked for its two columns one call at a time,
  because beside `lstart` macOS silently cuts `command` to a few characters, and its stamp is read
  under `LC_ALL=C` so a terminal in another language cannot decide whether PPMA recognises its own
  daemon. Anything unreadable, cut short, or ambiguous reads as "not PPMA's", and nothing is
  signalled on a refusal. The page re-reads it in `tests/hyper_agent/adapters/local/test_process_host.py`
  and the live check against a real process is what caught the truncation and the resolved
  executable path that a mocked `ps` had hidden.
