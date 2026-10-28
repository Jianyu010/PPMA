- 2026-10-28 — **A reviewed mission can now be delivered, without the mission holding a credential
  (#1826)**: `POST /_local/deliveries` is the owner's confirmation that one completed dispatch's
  `mission.patch` goes to a target, and `GET /_local/deliveries` lists the records. The step is a
  target-neutral port (`common/delivery.py`) rather than a GitHub feature: `runtime/outbound.py`
  reads the committed patch and `mission-base.txt` (newly collected by `CheckoutHarness`), checks
  the dispatch completed and that a repo-bound target names the same repository the work did,
  hands one request to the target adapter wired in `bootstrap`, and commits a `deliveries/<id>`
  record through the Core before and after the external write. The id is derived from the dispatch
  and target, so a repeated confirmation returns the recorded success instead of opening a second
  pull request and a retry reuses the same branch, title and body. The first target opens a
  **draft** pull request from `ppma/mission/<dispatch>` with `PPMA_GITHUB_TOKEN`, passed to Git
  through `GIT_CONFIG_*` rather than argv or `.git/config`; it requires the recorded base commit
  to be on GitHub, and its child Git reads none of the owner's configuration, hooks or `GIT_*`
  pointers. PPMA never merges or force-pushes. ADR-0049.
