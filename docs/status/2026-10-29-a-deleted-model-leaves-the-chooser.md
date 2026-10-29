- 2026-10-29 — **A deleted model leaves the chooser it was deleted from (#773 §8.2)**: the card
  drew its local rows from two copies of PPMA's state — the newest install record it offers to
  delete and the list of installs the page read when it opened — and a delete replaced only the
  first. The record it had just been asked to remove stayed in the list, so the model the owner had
  deleted went on reading «Installed» in the chooser with a «Use this model» button whose attach
  the service refuses, because the bytes are gone, until the page was reopened. The answer that
  removes the bytes now also removes the record from the list and drops a draft that named it, so
  the chooser falls back to the model that is bound or installable. The page is redrawn from that
  same list, so nothing it shows can outlive the response that deleted it. Pinned in
  `tests/api/test_gui_local_actions.py` by deleting the newest model from a card holding two, red
  before the change: the deleted row, its attach button and its name all survived the press.
