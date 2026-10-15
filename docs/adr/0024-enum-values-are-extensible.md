# ADR-0024: Enum values are extensible (tolerant reader covers enum values)

- Status: Proposed
- Date: 2026-10-14

## Context

`docs/contract.md` §3 says consumers ignore unknown fields and unknown `type`s, so additive changes
are non-breaking. It says nothing about unknown **enum values**. #87/#139 added `app` to the
response enum `StatementOrigin` and recorded it as additive; oasdiff (`breaking.py`, ADR-0003)
reports a new response enum value as an error (`response-property-enum-value-added`), so `main`
failed `contracts-breaking` against `contracts-v0.2.0`. #243 stopped the failure by keeping `app`
off the wire and showing it as `inferred`, which loses the distinction #139 protects (an app's
authoritative record is never an inference).

A breaking-change gate cannot be right until "breaking" is defined for enums. Alternatives:

- **(a)** Extend the tolerant-reader rule to enum values: a consumer maps an unknown value to a
  documented fallback, so adding a value is additive.
- **(b)** An added enum value is breaking and needs a minor bump (`contracts-v0.3.0` for `app`).

(b) makes every new value a release and pushes consumers to track PPMA's newest contract. That
conflicts with the compatibility stance in the owner's review of #230: PPMA must not break a
consumer already shipped, and consumers (suites now, third-party connectors through the bridge
later) move on their own schedule.

## Decision

1. **Tolerant reader covers enum values.** A consumer MUST accept an unknown value of an enum it
   reads and treat it as that enum's documented fallback (`docs/contract.md` §3). An enum without a
   documented fallback is read as if the field were absent.
2. **Adding an enum value is additive** (non-breaking). Removing, renaming or changing the meaning
   of a value stays breaking (minor bump on 0.x, AGENTS.md §6).
3. **Fallbacks:** `StatementOrigin` → `inferred` (the weakest claim). New fallbacks are documented
   next to the enum in `docs/contract.md` when a value is added.
4. **Enforcement:** `breaking.py` runs oasdiff with `contracts/oasdiff-levels.txt`, which lowers
   `response-property-enum-value-added` to `info`. Every other oasdiff rule keeps its level.
5. `StatementOrigin.app` returns to the public wire (reverting #243's mapping); it is additive
   under this rule.

## Consequences

- New enum values ship without a release bump; consumers written against an older contract keep
  working, reading the new value as its fallback.
- Consumer code must not exhaustively match a contract enum without a default branch. The suite's
  stage already maps any unknown origin to a reading (`originKey`).
- The rule is enforced only as far as oasdiff checks; the severity file is the one place it lives.
