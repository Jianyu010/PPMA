# AI code review: deployment and scope

Issue: #275. Proposed policy: ADR-0025. This is **not** part of the
required gate, and should not be installed as a required Ruleset context.

The optional workflow is \`.github/workflows/ai-review.yml\`. It uses
\`pull_request_target\` and executes \`scripts/ci_ai_review.py\` from the trusted
base commit only. It reads the PR's patch through GitHub REST; it does not
checkout or execute PR code. The model has no code execution or GitHub tools.

## Before enabling

An administrator must explicitly approve sending proprietary PR patches to
the chosen model provider, including retention and organizational policy.
Set the repository Actions variable \`AI_REVIEW_ENABLED\` to \`true\` and the
Actions secret \`AI_REVIEW_API_KEY\` to the selected provider's key. Optionally set
\`AI_REVIEW_MODEL\`; otherwise the default is \`gpt-4.1-mini\`. The script currently
uses OpenAI Chat Completions JSON output through HTTPS; changing providers
requires a reviewed adapter change. Do not paste credentials into YAML or comments.

Unconfigured, disabled or failed model review is not evidence of success. The
secret is exposed only to the trusted workflow; \`pull_request_target\` must never
execute untrusted candidate code. The caller has \`pull-requests: write\` only to
post the advisory comment, and cannot set statuses or labels.

## Reviewer checklist

For each result, a maintainer asks whether the cited changed file actually
supports the claim. Pay particular attention to:
- Public contract backward compatibility and tolerant enum readers
  (ADR-0012 and ADR-0024), never newest-SHA equality.
- Agent/application boundary and provenance semantics.
- CI bypasses: missing checks, \`continue-on-error\`, swallowed failures,
  untrusted execution and altered required contexts.
- Retry/idempotency, authorization, rollback and failure-path contracts.
- Missing negative coverage or unreviewed golden changes.

The AI comment is a triage aid, not proof. \`ready\` remains a maintainer-only
signal, deterministic and scenario checks remain required, and the model cannot
approve or merge code.

## Operational limits

The reviewer skips patches that are binary, too large, or more than 40 files.
An empty findings list means only that this bounded model pass found no
high-confidence issue; it does not certify tests, architecture or behaviour.
The script uses best-effort credential redaction, not a guarantee of sanitization.
Duplicate comments are avoided by updating the previous bot comment when found
among the first 100 issue comments. If there are more comments, an occasional
duplicate is possible; this does not affect required CI.

Test locally, without provider credentials:

\`\`\`bash
uv run --locked pytest -q tests/ci/test_ai_review_gate.py
\`\`\`

Run production acceptance on a non-sensitive test PR after repository approval.
Leave this workflow out of the required Ruleset status checks.
