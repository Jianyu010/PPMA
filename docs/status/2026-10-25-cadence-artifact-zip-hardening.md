# 2026-10-25 — Fail-closed cadence artifact ZIP evidence (#1284)

The read-only `scripts/ci_cadence_actions.py` verifier now rejects empty-evidence ZIPs, unsafe Windows drive/UNC/ADS paths, path aliases and duplicate members (including slash and case variants). ZIP decoding failures (including corrupt LZMA streams) are normalized to a structured `BLOCKED` decision instead of aborting the evidence collector; valid LZMA evidence remains readable.

Synthetic, offline regression cases exercise malformed/zero-byte archives, Windows paths, duplicate members, ZIP reader exceptions, and valid non-empty nested proof. Existing Nightly check/soak/live and release workflows, tag writes, candidate selection and Gate Queue remain unchanged. This validator authenticates ZIP provenance and bytes, **not** Weekly or release policy; #1283 owner approval and #1288 genuine platform/manual evidence remain required before any new stable-release gate can be enabled.

Use cases: not needed because this is a read-only CI evidence trust-boundary fix with no product capability change.
