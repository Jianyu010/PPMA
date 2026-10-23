- 2026-10-23 — **Codex runs prompts over its 1,048,576-character limit (#1261)**: Codex refused
  every full-surface decide prompt (`input_too_large`), so decide always failed on Codex and the
  failures marked the engine down. In same-session mode, a fresh prompt over the limit is now sent
  as turns of at most 1,000,000 characters cut at line ends, the last one carrying the question;
  later asks resume with only what changed. Outside a session, an over-limit prompt fails before
  any run as a request error naming the limit, never as an engine outage. Live: a 1.26M-character
  prompt went as 2 parts, and the next ask was 99.9% cached.
