- 2026-10-21 — **Every click shows at once (#739)**: the clicked button spins with an "…ing"
  label until PPMA confirms the step (`js/pending.js`; inventory in
  `docs/specs/gui-click-feedback.md`). Ask keeps its text until `POST /_local/requests` returns,
  then shows the "Received" card at once and how far PPMA is with it; a send unconfirmed in 15 s
  says so. Gmail/Calendar connect, connector add, linking and model tests outlive the panel: the
  home screen spins "Signing in to Gmail…" until it can be linked. Question windows spin
  "Sending…", say "Received" and close, or say why PPMA did not take the answer.
