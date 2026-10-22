- 2026-10-22 — **The live meal test accepts a second extract pass (#1110)**: the Ingestor asks
  `ingest.extract` again when the model names other categories; the test now expects gate, one or
  two extracts, then jurisdiction, so a valid answer no longer fails the night.
