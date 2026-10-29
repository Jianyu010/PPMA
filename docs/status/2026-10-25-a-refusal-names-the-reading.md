- 2026-10-25 — **A refusal names the reading that withheld the model (#773)**: §8.5 line 210 lets
  a machine that is short of memory be offered the lightweight model and the API alone, and the
  chooser's list applies that rule alongside "does it fit" and "is there room on disk". The confirm
  step re-derived all three by hand, so it had a sentence for an unread volume and one for a short
  one and then `"{id} is not a candidate this machine can install"` for every remaining case —
  including a model the machine can hold and is only busy right now, and a machine whose memory
  could not be read at all. That second sentence is false in both: the model is a candidate, and
  nothing about it was measured. `catalog.withheld()` is now the one decision and returns which rule
  kept a candidate off the list; `recommend()` builds the list by asking it, `fits()` asks it and
  ignores the pressure answer, and the confirm step dispatches on the same code, so a refusal can no
  longer contradict the note under an empty list. Two sentences are new (tight memory, unread
  memory) and a machine too small for the model keeps the old one, which is true there and which the
  note explains: freeing space would not help it. Checking the order turned up a live contradiction:
  on a 3 GB machine with an unreadable volume the old code blamed the volume while its own note gave
  the memory as the reason.
