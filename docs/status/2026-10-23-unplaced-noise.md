- 2026-10-23 — **Rule 12 stops telling the user about their own GitHub work (#1278)**: an
  `unplaced` item that is blank or says "nothing"/"none" is dropped, and the prompt asks for an
  empty list and counts only PPMA's own actions. An app may declare an event type
  `responds_to_ppma: false` (contracts, additive, ADR-0032 Amendment 3, proposed), and the Core
  then marks nothing unplaced for it; the `code` connector declares every event so. The notice
  reads "A reply PPMA can't connect": what the event says, what it seems to answer, and "PPMA
  won't act on it; if you did that yourself, tell PPMA."
