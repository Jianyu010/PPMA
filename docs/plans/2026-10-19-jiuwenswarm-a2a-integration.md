# Issue #807 — JiuwenSwarm backend integration plan

- Date: 2026-10-19
- Status: **Proposed; no runtime integration shipped by this plan**
- Tracker: [#807](https://github.com/Jianyu010/PPMA/issues/807)
- Existing architecture: [ADR-0028](../adr/0028-hyperagent-scope-ports-and-failures.md), [ARCHITECTURE.md](../../ARCHITECTURE.md) §2.1, [engine runtime settings](../specs/hyperagent-runtime-settings.md)

## 1. What #807 does and does not yet specify

The issue currently says only "jiuwenswarm model backend". There are at least two different products
behind that phrase:

1. **Use an LLM already configured *inside* JiuwenSwarm.** JiuwenSwarm's model settings name
   OpenAI-compatible model providers. PPMA already supports those providers through
   `OpenAIAgent`/`LLMClient`; pointing PPMA directly at a model's authorized API is not a new
   JiuwenSwarm integration.
2. **Call a running JiuwenSwarm *agent* from PPMA.** This is distinct from a model vendor:
   JiuwenSwarm can plan, call tools and delegate to other agents. Its A2A gateway is a
   documented, opt-in external protocol. This plan addresses that case.

**Proposed product scope:** start with *bounded delegated agent work* (PPMA's east-side
`Harness`); do not silently treat a tool-capable remote agent as a pure south-side
`Agent.ask` model. In particular, do not add a decorative "JiuwenSwarm" provider option that
routes to `/chat/completions` without confirming the remote server implements that API.

This is a **decision to review**, not a claim that the author of #807 has selected it. A
pure-inference `Agent.ask` integration is possible later only if the target JiuwenSwarm
deployment can guarantee a no-tools/no-side-effects mode for the full request.

## 2. Evidence and protocol boundary

Upstream JiuwenSwarm is an Agent system, not a model vendor:
[upstream project](https://github.com/openJiuwen-ai/jiuwenswarm).

Its [A2A integration guide](https://github.com/openJiuwen-ai/jiuwenswarm/blob/develop/docs/en/A2A.md)
documents an **opt-in** Gateway A2A server, normally listening at
`http://127.0.0.1:19100/a2a` after `A2A_SERVER_ENABLED=true`, with an Agent Card at
`/.well-known/agent-card.json`. The guide shows JSON-RPC `SendMessage` and
`SendStreamingMessage`. The *currently documented* `a2a-sdk` optional installation,
protocol version and message/artifact response shapes must be checked against a pinned
JiuwenSwarm version before implementing a transport. Upstream currently documents
`A2A_SERVER_EXPOSE_REASONING=true` as the default: the gateway can emit thinking content as
working-state events. A client must not save or surface such events as a final report, evidence,
provenance, or logs. Prefer requiring this server option to be disabled, and filter defensively
on the PPMA side as well. The ordinary JiuwenSwarm web UI port
and its model `api_base` are **not** the A2A endpoint.

The [model configuration guide](https://github.com/openJiuwen-ai/jiuwenswarm/blob/develop/docs/en/Configuration.md)
instead describes models *used by JiuwenSwarm*, such as OpenAI, DeepSeek and DashScope.

Suggested boundary (no new PPMA north-contract routes):

```text
PPMA Runtime -> Missions -> Harness (port)
                                |
                                v
                JiuwenSwarmA2AHarness (HyperAgent adapter)
                                |
                        outbound A2A request
                                |
                      JiuwenSwarm Gateway
                                |
                           AgentServer
                                |
                  final result + provenance
                                v
             bounded proposal -> Core review/commit
```

The A2A adapter is an *outbound* client. PPMA does not expose an inbound A2A gateway and
does not let the remote agent commit directly to the Core, issue north-contract commands,
write storage, or impersonate PPMA-owned apps.

## 3. Security conditions before any implementation ships

- **Effect boundary:** A remote JiuwenSwarm deployment may execute its own tools *before*
  producing an A2A result. "Its output is only a proposal" is insufficient to prevent those
  upstream side effects. Admission requires a verified read-only/no-side-effects deployment
  profile enforced on the JiuwenSwarm side, **or** a separately reviewed, owner-approved
  delegation policy which explicitly grants those effects. If neither is available, refuse
  to enable the backend. Merely telling the agent "do not use tools" is not enforcement.
- **Trust and data flow:** The Core's flow check must authorize the entire outgoing
  `DispatchEnvelope` (goal, criteria, context, attachments and free text) *before* transport.
  **Do not assume `ClearedAgent` covers this:** it guards the `Agent.ask` port, while the
  proposed A2A adapter would implement the separate `Harness.run` port. Explicitly implement
  and test a fail-closed harness-level clearance guard using the existing `EngineTrust` and
  sensitivity-label semantics, including `None`/unlabelled sensitivity. Never infer `local`
  trust from a 127.0.0.1 URL. Changing endpoint, identity, or model/agent profile invalidates
  a previously pinned clearance.
- **Endpoint:** Require an explicit owner-configured A2A URL. Prefer loopback; require HTTPS
  for remote traffic, with any insecure remote HTTP opt-in subject to the existing URL policy.
  Reject URL-embedded credentials, fragments, redirect chains and non-HTTP(S) schemes.
  Validate the actual resolved/connected address against the configured destination to guard
  against DNS rebinding and *unapproved* private-network/metadata access (a pinned
  loopback endpoint is allowed); re-check after
  endpoint changes. Do not follow Agent Card-supplied URLs without explicit same-origin and
  endpoint-policy validation. No automatic fallback to an untrusted A2A server.
- **Credentials:** Store bearer tokens only in the existing native OS keychain, never in
  `engines.json`, logs, cassettes or A2A payloads. A draft probe must not silently reuse a
  saved secret when the endpoint changes. Do not load credentials from the external agent's
  runtime automatically.
- **Session isolation:** Each PPMA dispatch gets a fresh A2A message/context identity; no
  unrelated dispatch inherits a prior agent's conversation or workspace. Do not send the PPMA
  owner token, app tokens, data directory path, or raw unapproved file URIs.
- **Budgets and failures:** Bound connect/read/wall time and response bytes, count calls and
  expose provenance. A remote agent can spend tokens or money **outside** PPMA's `Agent.ask`
  policy: `missions.worker` only post-checks reported usage and cannot pre-authorize remote
  spend. Before submission, reject dispatches with hard cost/token ceilings unless the pinned
  JiuwenSwarm deployment proves it can enforce them server-side; absent trustworthy usage,
  never represent a budget-limited run as within budget. Classify network loss, timeout, 429
  and 5xx as transient *for diagnosis*, but do **not** automatically replay a possibly
  accepted agent task through *any* layer of PPMA's retry/resume path: stateful executions can
  repeat tool effects. Establish a recover/status/cancel protocol or fail closed when submission
  outcome is ambiguous. Cancellation of local waiting is **not** evidence that the remote job
  stopped. In the upstream `develop` A2A implementation inspected on 2026-10-19
  (source blob `8c09c124`), `_A2AAgentExecutor.cancel` sends a `TASK_STATE_CANCELED` status
  and closes the event queue, but does not visibly terminate the running internal request;
  a cancellation acknowledgement therefore cannot certify that remote effects stopped.
  Recheck against the pinned release before claiming cancellation guarantees. Non-success
  terminal states and malformed responses must never become a successful empty output.
- **Output authority:** Remote text, proposed actions, tool transcripts and attachments are
  untrusted. Stage only *final, validated* results as mission output; the existing Core
  reviews/commits. Do not turn A2A working-state/reasoning/streaming events into PPMA evidence,
  persistent diagnostic logs or user-visible answers. Apply bounds/redaction before staging,
  and never accept remote claims of calibrated confidence, completed app commands, trusted
  provenance, or already-authorized side effects.

A product decision allowing a side-effecting external harness without these guardrails
requires a new *proposed* ADR and the owner's acceptance; it cannot be smuggled into an
adapter PR.

## 4. Proposed implementation slices

### A. Define an enforceable deployment contract (blocking)

- [ ] Confirm whether #807 means **agent delegation via A2A** or **pure model inference**.
- [ ] Pin a JiuwenSwarm tag and capture real Agent Card, one `SendMessage` response,
      one task error and a timeout/pending task. Document auth and cancellation semantics.
- [ ] Prove the target deployment can enforce read-only/no-side-effects, or submit a reviewed
      effect-authorization ADR. Until then, no selectable production backend.
- [ ] Choose whether the external agent receives only task text, or a bounded set of
      attachments. Default to text-only; unsupported media must be rejected, not discarded.

### B. Isolated adapter + offline conformance tests

- [x] Add reusable `adapters/harnesses/trust.py:ClearedHarness` to enforce the existing
      `EngineTrust` labels across `Harness.run`. Add deterministic regression tests under
      `tests/hyper_agent/adapters/test_harness_trust.py` for unknown/context labels,
      no-egress refusal, allowed clearance and worker failure staging. **Not yet wired into
      live PPMA, and test execution/CI is still pending while #831 is Draft.**
- [x] Add `src/ppma/hyper_agent/adapters/harnesses/jiuwenswarm_a2a.py` implementing
      **offline text-only JSON-RPC request/final-result parsing** behind an injected async
      transport, with no bundled HTTP transport or bootstrap wiring.
- [x] Add fake-transport tests under
      `tests/hyper_agent/adapters/test_jiuwenswarm_a2a.py` for completed/pending/failed
      tasks, JSON-RPC/task identity mismatch, filtered thinking events, unsupported parts,
      input/response byte bounds, hard budget refusal, disconnected ambiguous POST,
      concurrent contexts and worker failure staging. Tests are **committed, not run**.
- [ ] Implement a real, bounded HTTP transport only after the target version, server-side
      effect-disablement, auth, DNS/redirect policy and task reconciliation are verified.
      **Partly done, still unwired:** `adapters/harnesses/jiuwenswarm_http.py` now holds the
      transport *policy* — resolve once and pin the address (TLS still verifies the host name),
      `https`-only for a remote gateway with every answer required to be public, plain `http`
      only for an all-loopback gateway behind an explicit switch, no redirects and no
      environment proxies, a fixed response byte cap, bearer auth that never reaches an error,
      a `DeploymentAttestation` gate (tools disabled/read-only, reasoning not exposed) and a
      same-origin, pinned-protocol Agent Card probe. Nothing builds it from `bootstrap`, and
      the target version, server-side effect-disablement and task reconciliation are unverified
      against a live gateway, so this item stays open.
- [ ] Keep A2A SDK imports (if needed) inside `hyper_agent.adapters`, under an optional
      `pyproject.toml` extra; no new `core`, `missions` or contract imports of vendor SDKs.
- [x] Map a text-only mission envelope -> fresh `SendMessage` request and a validated
      completed `response` text artifact -> proposal and local request provenance. Unknown
      remote usage remains unknown; hard token/cost budgets and nonempty stop conditions
      without server-side enforcement are refused before transport. Multiple final
      `response` artifacts also fail closed rather than being concatenated.
      The adapter itself calls `EngineTrust` clearance prior to transport (in addition to
      the reusable `ClearedHarness` wrapper).
- [ ] Add authenticated network transport, usage reconciliation and any broader supported
      A2A media only after pinned real protocol fixtures and approved security controls.
- [ ] Define attempt identity and reconciliation across worker timeout, Core re-dispatch and
      process restart, or keep retries/recovery disabled for ambiguous remote submissions.
      Ensure this cannot accidentally reuse a remote task/context identity.
- [ ] Enforce the connection, payload, task and cancellation bounds above.
- [ ] Reuse the `tests/hyper_agent/conformance` approach with a fake A2A transport.

### C. Explicit configuration + manual live verification

- [ ] Wire only in `bootstrap`; provide optional owner configuration and connection test
      that never contains user context or performs background/billable inference.
- [ ] Keep the existing OpenAI, Claude Code, Codex and opencode selections unchanged.
      Show JiuwenSwarm as a *delegated-agent backend*, not as a regular model vendor, until
      the pure-`ask` profile has been demonstrated and accepted.
- [ ] Add setup documentation: JiuwenSwarm start, A2A channel opt-in, endpoint,
      security profile, credential handling, and a clearly marked live smoke test.
- [ ] Update `ARCHITECTURE.md` and `AGENTS.md` §2 alongside a shipped behavior change.
      If a boundary/stack changes, submit a proposed ADR first.

## 5. Regression/acceptance matrix

All PR CI tests are **offline**, with fake A2A responses and zero real model/tool calls,
per `AGENTS.md` invariant 12.

| Scenario | Expected result |
|---|---|
| Plain final reply | One bounded proposed result, with adapter identity and request trace |
| A2A accepted-but-pending task | Not mistaken for a final answer; awaited or explicitly failed |
| Malformed envelope, missing text, nonterminal status | Typed permanent failure; no Core commit |
| HTTP 429 / 5xx, transport timeout | Preserve diagnostic distinction, but never classify a possibly accepted A2A submission as retry-safe |
| Ambiguous submission (disconnect after send) | No re-send until remote task identity is reconciled |
| Cancel/deadline during a long task | Stop waiting; attempt bounded remote cancellation where supported, never assert it succeeded without proof |
| Remote spend unknown, hard token/cost budget set | Refuse preflight unless deployment enforces the budget, never silently report zero spend |
| Nonempty remote stop conditions | Refuse before egress until server-side enforcement is available |
| Duplicate final response artifacts | Reject ambiguous responses rather than combine multiple answers |
| Untrusted A2A Agent Card or rebinding address | Refuse cross-origin/private-network/metadata egress before disclosure |
| Overlarge payload/response, unsupported media | Reject before disclosure / reject bounded response |
| Harness-level `EngineTrust` rejects labels, including unknown sensitivity | Zero HTTP requests (the `Agent.ask`-only `ClearedAgent` is not sufficient) |
| Flow policy refuses health/personal context | No outbound A2A request; no sensitive data leak |
| Saved endpoint/key changed | Old trust pin and credential never silently reused |
| Two concurrent tasks | Separate A2A context IDs; no cross-task history or result mixing |
| Working-state stream includes reasoning/tool traces | Excluded from final proposal, evidence, logs and user feed; final-only output |
| Untrusted remote tool claims a command was executed | Still only a proposal; PPMA does not mark an app outcome |
| Offline/disconnected JiuwenSwarm | Honest status and diagnostics, no fake "Connected" |
| Existing fake/OpenAI/CLI adapters | No behavior or GUI regression |

A separate **manual, opt-in** live test may exercise the selected JiuwenSwarm version
with a synthetic, non-sensitive task and *disabled tools*. The report must show which
JiuwenSwarm version, A2A configuration and permissions were actually tested.

## 6. Definition of done for #807

#807 is complete only after (1) its intended integration type is confirmed, (2) a
working adapter is wired into the real PPMA execution path, (3) trust/effect/session
boundaries are enforced and tested, (4) the offline conformance and PPMA CI gates are
green on the latest commit, and (5) a manual documented live A2A interaction is
successful. **This plan PR meets none of those runtime acceptance checks by itself.**

Avoid merging this plan as if it implemented the backend. Subsequent implementation PRs
should use `Part of #807`, with `Closes #807` reserved for the actual acceptance closure.
