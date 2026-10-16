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
Set the repository Actions variable `AI_REVIEW_ENABLED` to `true` and the
Actions secret `AI_REVIEW_API_KEY` to a newly rotated provider key.
The currently reviewed workflow pins GLM-5.3 and its HTTP endpoint; see
the temporary deployment section below. The script uses OpenAI-compatible Chat Completions JSON output. The current
gateway is explicitly unencrypted HTTP; changing its approved configuration
requires a reviewed workflow and integrity-gate change. Do not paste credentials into YAML or comments.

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

The reviewer partitions text patches into bounded requests of at most 40 files and 45,000 characters each (maximum six batches). Binary files, individual oversized patches and work exceeding the total budget are marked incomplete rather than silently omitted.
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

## Multi-batch review, ownership and human-less migration

- All PR file pages are enumerated; the external API reviewer analyzes complete text patches per batch.
- Each finding must refer to an actual added line in its own patch. A failed or invalid batch makes the entire review incomplete, not a pass.
- At most eight high-confidence findings are displayed; omitted findings are explicitly counted and require triage.
- Review stays SHA-bound and its comment is updated idempotently even after the first 100 PR comments.
- The repository already has OpenCode Review on a private self-hosted runner. Use it as the **default internal reviewer**. Keep this external API reviewer opt-in, as a deliberately approved fallback or second opinion, to avoid duplicate bot reviews and unauthorized external source disclosure.
- Neither review provider may set a required status, impersonate a maintainer's ready label, or trigger merge. The separate pure policy function in scripts/ci_admission_policy.py is an offline prototype only.

See docs/ops/humanless-ci-migration.md for the staged policy and deployment prerequisites.

## Machine-readable offline evidence

The reviewer additionally supports an optional AI_REVIEW_RECEIPT_PATH environment
variable. When set by trusted code, it writes a SHA-bound JSON receipt after
publication and re-checking the current PR HEAD. Coverage is 'complete' only
after all model batches validate; otherwise it is 'incomplete'. The receipt
includes batch/file counts, findings and omitted-finding counts. The pure
ci_admission_policy.evaluate() function understands the receipt shape, but
neither it nor an arbitrary JSON file is proof of authentic GitHub Checks.
Do not publish a receipt from a candidate checkout or trust one supplied by a PR.


## Configuring a different OpenAI-compatible model gateway

**Temporary PR #230 configuration (2026-10-16, explicitly requested):**
The trusted workflow pins `AI_REVIEW_MODEL=GLM-5.3`,
`AI_REVIEW_BASE_URL=http://113.46.219.251:8080/` and
`AI_REVIEW_ALLOW_INSECURE_HTTP=true` in the job environment. The
integrity gate locks all three values, so changing them requires review.
No API key is committed. **This is a temporary insecure exception:**
once enabled, private PR diffs and the model API credential cross a
public unencrypted HTTP connection. Switch to a verified HTTPS address
and remove this override before using confidential/production data.
The model's response format and endpoint path have not been verified
against this service.

The reviewer accepts these environment variables; a future reviewed
workflow revision may return to repository Variables:

- `AI_REVIEW_BASE_URL`: provider base URL, e.g. `http://113.46.219.251:8080/`;
  the script appends `/v1/chat/completions` (or `/chat/completions` when the
  base already ends in `/v1`), unless a full `/chat/completions` path is given.
- `AI_REVIEW_MODEL`: actual provider model ID; currently pinned to `GLM-5.3`
  in the workflow. The Python default is `gpt-4.1-mini` only when unset.
- `AI_REVIEW_ALLOW_INSECURE_HTTP`: leave unset/false for HTTPS deployments.
  It **must** be exactly `true` for an external HTTP endpoint. This explicit
  exception exposes API credentials and private PR source text to network
  interception and must **not** be used for confidential or production code.

Use the repository **Actions Secret** `AI_REVIEW_API_KEY` for the service's
credential. **Never** store it in YAML, commits, Variables, PR comments, or logs.
If a key has appeared in chat or another insecure channel, rotate/revoke it
and use a newly issued key. Confirm the provider's acceptable disclosure and
retention policy before enabling the workflow for a private repository.

Preferred setup: expose the gateway through a verified TLS reverse proxy
(HTTPS), configure `AI_REVIEW_BASE_URL=https://.../v1`, and do not set the
insecure-HTTP override. The model POST refuses redirects to prevent a provider
redirect from forwarding the token or patch to a different host.

This is **advisory only**. The GitHub workflow is still loaded from the
trusted default branch via `pull_request_target`; adding settings to a PR
branch does not turn them on until the reviewed workflow is merged to main.
Tests mock transport and never send a real API key or private PR patch.
