// The chooser joins reviewed downloads, verified install records and the active binding.
// A saved record is not proof that bytes still exist: the attach endpoint verifies them again.

export function localModelChoices(view, candidates, installs = []) {
  const current = view?.local?.deployment_mode !== "none" ? view?.local?.model : null;
  const jobs = Array.isArray(installs) ? installs : [];
  const choices = new Map();
  for (const candidate of candidates?.candidates ?? []) {
    const job = jobs.find(item => item.phase === "ready_unprofiled"
      && item.model === candidate.model && item.digest === candidate.digest);
    choices.set(candidate.model, { model: candidate.model, candidate, job: job ?? null });
  }
  for (const job of jobs) {
    if (job.phase === "ready_unprofiled" && !choices.has(job.model))
      choices.set(job.model, { model: job.model, candidate: null, job });
  }
  if (current && !choices.has(current))
    choices.set(current, { model: current, candidate: null, job: null });
  return [...choices.values()].map(choice => ({ ...choice, current: choice.model === current }));
}

export function selectedLocalModel(choices, draft = null) {
  return choices.find(choice => choice.model === draft)
    ?? choices.find(choice => choice.current)
    ?? choices.find(choice => choice.candidate?.digest)
    ?? choices[0]
    ?? null;
}
