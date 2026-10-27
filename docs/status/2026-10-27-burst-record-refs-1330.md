- 2026-10-27 — **Within one intake burst a record can bind to the entry another record creates
  (#1330)**: an `entry_id` argument or a link's `to` in a jurisdiction answer may say
  `record:<n>`, the entry record `n` lands on in this answer (`core/ingestor/record_refs.py`).
  Applications naming one apply after the others, so the answer's order does not matter; one
  whose reference nothing resolved is dropped and rule 20 keeps its record. The burst addition
  (prompts doc §3a) tells the model to observe the first of two apps' reports of one item and
  reinforce with the other by `record:<index>`, so they end as one entry with both handles.
