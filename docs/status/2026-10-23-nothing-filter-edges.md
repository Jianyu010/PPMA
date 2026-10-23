- 2026-10-23 — **Rule 12's "nothing" filter reads edge answers right (#1282)**: an `unplaced`
  item phrased negatively ("no invitation from PPMA was sent", "none of the messages PPMA sent
  reached Alex") is kept as a finding; only a bare "no" or a "no" followed by its reason ("nothing
  — the user opened the PR himself") is dropped, and so are placeholders ("-", "N.A.") and filler
  ("There is nothing unplaced"). `responds_to_ppma` fails open on a stored manifest that is not
  an object instead of aborting the replay.
