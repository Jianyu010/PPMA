- 2026-10-25 — **Tight memory is read, and narrows the offer to the light model (#773)**: §8.5
  line 206 asks the hardware probe for "current memory pressure" and it reported total memory and
  free disk only, so §20 B12's memory half had no reading to act on. The probe now reads it
  without a shell: on macOS the level the kernel keeps for itself, read through `libc` from
  `kern.memorystatus_vm_pressure_level` (1 normal, 2 and 4 tight), on Linux `MemAvailable` against
  the reserve line 208 names (`max(4 GiB, 25% of RAM)`), and `unknown` on any other platform —
  which withholds nothing, exactly as before the field existed. It is weather, not identity:
  `memory_pressure` sits outside `snapshot_id` beside free disk, because another app taking memory
  while the chooser is open must not read as "the machine changed". `recommend()` applies line 210
  to it — a machine short of memory is offered the lightweight model and the API, never a heavier
  tier that would thrash — while `fits()` still answers the pure hardware question, so a saved
  choice keeps being checked against the machine it was made on.
