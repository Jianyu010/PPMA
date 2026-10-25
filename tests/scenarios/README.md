## PPMA scenario reservoir (Issue #1285)

The checked-in `scenario.yaml` and `cases/<slug>/case.yaml` files are the canonical, reviewed
inventory. The generated GitHub index is a view, not a separate authority.

```
python -m tests.scenarios check
python -m tests.scenarios index
```

`make check` runs the first command offline. It rejects schema typos, duplicate or unsafe IDs,
missing referenced files, empty pass predicates, invalid platform/backend/tier values, missing
coverage floors, unreasoned retirement/quarantine and the nightly cap including retry reserve.
Changing a semantic case field or the bytes of a declared fixture changes `case_hash`. Editing
titles and lifecycle labels does not. Cases refer only to committed **synthetic** data: never add
real user mail, calendars, health records, auth tokens, provider transcripts or private cassettes.

Each initial seed is deliberately marked `implementation: documented`, despite linking the existing
test assets it was inspired by with `source_tests`. The links establish a reproducible starting
point, **not** that an end-to-end scenario has run. A reviewer must provide a real `entrypoint`,
declarative setup and executable steps before changing implementation to `automated` or `in-suite`;
the runtime runner and artifact evidence are subsequent #1285 work. Until then every seed is
**NOT_RUN**, never PASS or green release evidence. No paid provider calls or CI release gate are
activated by this foundation. Any case run must bind to the exact candidate SHA, case hash, agent,
model, backend, platform and fixture revisions and fail closed on missing evidence (#1286/#1287).

To add a case, create a stable slug directory rather than a numbered file; give it `probation`
status, different `differs_by`, and semantic predicates. Keep the original case with `retired_reason`
if it is superseded. Use `check` and review the index diff. The weekly promotion and quarantined
vote behavior belong to #1286/#1284. Manual `case.md`/sign-off and distillation belong to #1291;
headless GUI execution belongs to #1293; the feature-PR gate belongs to #1292, in report-only mode
until #1283 approves the policy. Existing `make soak`, `make live`, and their strict proofs stay on.

The pinned, never-closing index is #1370. Generate it from `index` on a known main SHA;
the issue itself must never be closed by PR keywords. #1285 is the completed implementation
tracker, not the protected index. PR hygiene enforces the #1370 guard immediately and reports
feature-case coverage/declaration findings as warnings until #1283 D2 is decided.
