- 2026-11-01 — **A live, SHA-bound trace of the reviewed mission publication path (#2003)**: the
  owner's issue #2106 (claimed by PPMA, `status/claimed`) asked for a missions-execution smoke
  test; the Commander dispatched mission `01M68EXB4ESBMQTM4387J0QNXF` (claude-code, GLM-5.3),
  which finished on 2026-10-31 at 07:57:24Z with one retained commit on branch
  `docs/missions-execution-smoke-2106`. The Commander then proposed publication as
  `inbox.deliver_mission` command `01M68FF4KC7C7EHSMQV5KAX5Q9` under decision
  `01M68FF4KCY5J4GT0EDYP6XAJ7`; the owner confirmed the Feed card, and delivery
  `01M68EXB4EKJG30CXXJW60Y4NR` recorded `requested_via: feed_confirmation` with that command and
  decision, publishing PR #2188 at commit `844c2a8ba06db9b06da3d23521f365874fa1e2ed` from the
  mission patch digest `108d6404…` (one file, one insertion). The Commander's
  `code.ready_for_review` command `01M68FK7F57TA4MEEDXDYSR7X2` bound `expected_head` to that SHA
  and ran only through the owner's in-app confirmation: its `command.outcome`
  `01M68FKPD7ATAD12G0000001NK`, recorded by the `code` app 15 s later at 08:00:55Z, carries
  `path: "asked"`, and the command's calibration label says `path: "asked"` too. No separate
  confirmation command id exists: the answer is recorded on that outcome. It read GitHub back as
  non-draft; `check` passed on that head, and `hygiene` passed once the owner added the missing
  `Part of #2106` link, which no connector tool can edit. The gate then went green on that head
  and the Tier 4 merger (`gate-queue.yml` `merge`, `scripts/ci_merge.py`) merged the PR at
  11:18:43Z (`5b907229`) as repository actor `Jianyu010`, outside PPMA's own runtime, putting the
  mission's note on main. This is the live trace ADR-0051's verification boundary asked for;
  the PR-metadata gap it exposed stays open as #2237.
