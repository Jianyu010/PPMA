- 2026-10-25 — **The install row reads the record the server sends (#773)**: #1427 bound the
  routing card's key list to the consumer — `local.js`'s reads are parsed and demanded of the
  payload — but the install row's ten keys were checked against `InstallJob`, the model those
  endpoints serialise, rather than against an answer. That is one assumption short of the claim:
  `response_model` filters what leaves the process, so an endpoint can serve a record the model
  fully carries with a field removed, and a model-level check would stay green while the row went
  blank. No downloader is needed to ask the real question: the install fixtures already walk a job
  to its settled state against a stand-in runtime, so the test now posts a candidate, keeps the 202
  that opens the job and the terminal record the poll lands on, and demands all ten keys of both —
  a key missing from the first would blank the row for exactly as long as the owner is watching the
  download. Adding `response_model_exclude={"probe_seconds"}` to the job route makes the new test
  fail with `{'probe_seconds'}` named while `InstallJob` still carries the field, which is the
  defect the model-level check could not see; teaching the card to read `job.eta_seconds` still
  fails it too.
