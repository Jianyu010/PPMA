- 2026-10-22 — **Codex Core asks resume one session per task and send only what changed
  (#1199)**: with codex as the main engine, every ask was a new `--ephemeral` session and so a
  new prompt-cache key, and only Codex's own ~15k preamble was ever cached (jurisdiction and
  decide 3%, against 85–92% on an OpenAI-compatible URL). A Core ask now resumes its partition's
  session (working-directory slot, task, model, effort, sensitivity labels) and sends each
  section as unchanged, continued at its end, or whole. A surface rebase, half-again growth, 64
  asks, 10 idle minutes or a failed turn starts a fresh one. Usage is charged per turn and retired
  rollout files are deleted. Core codex asks run with `--disable plugins`: the owner's skills
  list changed run to run and broke every resume. Live: four resumed asks over a ~97k-token
  surface were each 100% cached. The mode is saved with the codex backend (`same` by default,
  `fresh` to opt out) and shown in the GUI only for codex. Spec: `hyperagent-runtime-settings.md`.
