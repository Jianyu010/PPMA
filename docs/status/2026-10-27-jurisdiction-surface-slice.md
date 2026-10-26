- 2026-10-27 — **The stages that create entries read a slice, not both whole surfaces (#1114)**:
  `ingest.jurisdiction`, `ingest.burst_jurisdiction`, `ingest.batch_jurisdiction` and the one-ask
  `ingest.intake` now carry the part of the surface closest to what they judge — the entries that
  share words or ids with them, the entries of the same app, plus the entries PPMA has work open
  on, the entries that hold work, the entries that hold the handle of an item the ask names
  (ADR-0046) and the durable `profile` tier — the first three packed first and uncapped, the
  profile tier packed next but within half the slice at most, so a long profile tier cannot crowd
  out the entries the records name —
  under `JURISDICTION_SLICE_TOKENS` (32k). A surface that fits the budget is still read whole
  through the stable layout, so nothing changes until a surface outgrows it; a sliced ask says it
  sees a part, so the model creates what no shown entry fits instead of judging against a surface
  it cannot see. The ranking moves out of the gate into `core/ingestor/closeness.py`, which the
  gate and these stages share (#950).
