# Issue #807 — JiuwenSwarm backend integration plan

- Date: 2026-10-19
- Status: **Merged on 2026-10-23 in [#1297](https://github.com/Jianyu010/PPMA/pull/1297)**, after
  being implemented and live-accepted the same day; see §7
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

- [x] Confirm whether #807 means **agent delegation via A2A** or **pure model inference**.
      #807 is **agent delegation via A2A**, in both roles: the main engine asks the gateway once
      per request and the dispatch roster may run a mission there.
- [ ] Pin a JiuwenSwarm tag and capture real Agent Card, one `SendMessage` response,
      one task error and a timeout/pending task. Document auth and cancellation semantics.
      **Partly done:** pinned `v0.2.7`; a live gateway's Agent Card and completed reply are
      recorded under `tests/live/fixtures/jiuwenswarm/`; auth is an optional bearer header.
      A remote task error, a pending task and cancellation semantics are still uncaptured.
- [ ] Prove the target deployment can enforce read-only/no-side-effects, or submit a reviewed
      effect-authorization ADR. Until then, no selectable production backend. **As built:** the
      owner attests tools disabled/read-only and hidden reasoning before the backend can be
      saved; the attestation is a statement, not remote proof, and that limit is unchanged.
- [x] Choose whether the external agent receives only task text, or a bounded set of
      attachments. Default to text-only; unsupported media must be rejected, not discarded.
      **Text only:** the envelope's goal, criteria and context are rendered as text; no
      attachment, file or workspace is ever sent.

### B. Isolated adapter + offline conformance tests

- [x] Add reusable `adapters/harnesses/trust.py:ClearedHarness` to enforce the existing
      `EngineTrust` labels across `Harness.run`. Add deterministic regression tests under
      `tests/hyper_agent/adapters/test_harness_trust.py` for unknown/context labels,
      no-egress refusal, allowed clearance and worker failure staging. **Shipped in #831
      (`f7f7570`), and the suite runs in PR CI.** The live path enforces the same labels through
      `ClearedAgent` and the roster's per-candidate `EngineTrust` check; `ClearedHarness` stays the
      guard for a direct `Harness.run`.
- [x] Add `src/ppma/hyper_agent/adapters/harnesses/jiuwenswarm_a2a.py` implementing
      **offline text-only JSON-RPC request/final-result parsing** behind an injected async
      transport, with no bundled HTTP transport or bootstrap wiring.
- [x] Add fake-transport tests under
      `tests/hyper_agent/adapters/test_jiuwenswarm_a2a.py` for completed/pending/failed
      tasks, JSON-RPC/task identity mismatch, filtered thinking events, unsupported parts,
      input/response byte bounds, hard budget refusal, disconnected ambiguous POST,
      concurrent contexts and worker failure staging. Tests run offline in PR CI with fake A2A
      responses.
- [ ] Implement a real, bounded HTTP transport only after the target version, server-side
      effect-disablement, auth, DNS/redirect policy and task reconciliation are verified.
      **Built and wired; reconciliation still open:** `adapters/harnesses/jiuwenswarm_http.py`
      holds the transport *policy* — resolve once and pin the address (TLS still verifies the
      host name), `https`-only for a remote gateway with every answer required to be public,
      plain `http` only for an all-loopback gateway behind an explicit switch, no redirects and
      no environment proxies, a fixed response byte cap, bearer auth that never reaches an
      error, a `DeploymentAttestation` gate (tools disabled/read-only, reasoning not exposed)
      and a same-origin, pinned-protocol Agent Card probe. `bootstrap.engine_runtime` builds it
      for a saved backend, and a live round trip was accepted on 2026-10-23 (§7). Server-side
      effect-disablement is still the owner's attestation, and there is no task reconciliation.
- [x] Keep A2A SDK imports (if needed) inside `hyper_agent.adapters`, under an optional
      `pyproject.toml` extra; no new `core`, `missions` or contract imports of vendor SDKs.
      **No A2A SDK was needed:** the JSON-RPC client is stdlib `urllib` in the adapter.
- [x] Map a text-only mission envelope -> fresh `SendMessage` request and a validated
      completed `response` text artifact -> proposal and local request provenance. Unknown
      remote usage remains unknown; hard token/cost budgets and nonempty stop conditions
      without server-side enforcement are refused before transport. Multiple final
      `response` artifacts also fail closed rather than being concatenated.
      The adapter itself calls `EngineTrust` clearance prior to transport (in addition to
      the reusable `ClearedHarness` wrapper).
- [ ] Add authenticated network transport, usage reconciliation and any broader supported
      A2A media only after pinned real protocol fixtures and approved security controls.
      **Partly done:** bearer auth ships; usage stays unknown and media is refused.
- [ ] Define attempt identity and reconciliation across worker timeout, Core re-dispatch and
      process restart, or keep retries/recovery disabled for ambiguous remote submissions.
      Ensure this cannot accidentally reuse a remote task/context identity. **Fresh identity
      per attempt ships; reconciliation does not**, so every ambiguous submission is a
      permanent failure and nothing is re-sent.
- [ ] Enforce the connection, payload, task and cancellation bounds above. **Connect/read
      time, payload and response bounds ship; cancellation is not claimed.**
- [ ] Reuse the `tests/hyper_agent/conformance` approach with a fake A2A transport.

### C. Explicit configuration + manual live verification

- [x] Wire only in `bootstrap`; provide optional owner configuration and connection test
      that never contains user context or performs background/billable inference.
      **Health** reads the Agent Card only; **Test connection** is the one billable probe.
- [x] Keep the existing OpenAI, Claude Code, Codex and opencode selections unchanged.
      Show JiuwenSwarm as a *delegated-agent backend*, not as a regular model vendor, until
      the pure-`ask` profile has been demonstrated and accepted. The GUI labels it
      **JiuwenSwarm (A2A)** and says it is a delegated agent.
- [x] Add setup documentation: JiuwenSwarm start, A2A channel opt-in, endpoint,
      security profile, credential handling, and a clearly marked live smoke test. See
      `docs/specs/hyperagent-runtime-settings.md` § "JiuwenSwarm A2A backend (#807)".
- [x] Update `ARCHITECTURE.md` and `AGENTS.md` §2 alongside a shipped behavior change.
      If a boundary/stack changes, submit a proposed ADR first. **No boundary changed:** the
      gateway is one more adapter behind the existing `ask`/`Harness` ports.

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

## 7. What shipped (2026-10-23)

**Engine kind.** `jiuwenswarm-a2a` is a main-slot backend. `bootstrap.engine_runtime` saves it
only with an endpoint, an attested deployment and, optionally, a bearer token; `system1` refuses
the kind. `JiuwenSwarmAgent` implements the `ask` port as one `SendMessage` per attempt, with a
fresh message and context identity and a one-re-ask shape contract, reading only the final
`response` artifact. `JiuwenSwarmA2AHarness` implements the dispatch port, and the roster offers
the slot as a text-only candidate with its own harness (`jiuwenswarm-a2a@main`); a dispatch with
a tool scope never routes there.

**Settings and credentials.** `engines.json` holds the endpoint, `a2a_attested` and
`allow_insecure_http`; the token is in the OS keychain bound to the endpoint URL (`#936`
semantics), so moving the slot to another gateway drops it. Trust pins are per endpoint, like per
API host (`#789`).

**GUI.** Settings → Backend offers **JiuwenSwarm (A2A)** with the endpoint, bearer token, optional
model, the required attestation checkbox and the loopback-HTTP switch. The connection light reads
`/_local/engines/health` (Agent Card only); **Test connection** waits for transiently unavailable
Agent Cards under one shared 180-second deadline, then performs one bounded synthetic ask. Permanent
endpoint, authentication, protocol or attestation failures stop immediately; no task is submitted
if the Agent Card never becomes ready.

**Wire shape fix.** The pinned gateway streams one text part per token and appends the assembled
answer as a last part. `parse_final_response` used to join every part, so a reply was reported
twice (`alpha\nbeta\ngamma\nalpha beta gamma`). It now drops the streamed parts only when the last
part is their exact restatement, and the recorded wire reply is an offline regression fixture.

**Live acceptance (2026-10-23, synthetic tasks only).** Against a loopback gateway on
`http://127.0.0.1:19100/a2a` started with `A2A_SERVER_ENABLED=true` and
`A2A_SERVER_EXPOSE_REASONING=false`, with the owner attesting read-only tools:

- `tests/live/test_live_jiuwenswarm_a2a.py`: 5 passed (card + bounded dispatch); the served card
  and reply are recorded under `tests/live/fixtures/jiuwenswarm/`.
- Engine runtime: save, health (`works`), draft probe, one `ask` (`5`) and a full `RosterHarness`
  dispatch (`completed`, engine `jiuwenswarm-a2a@main`, report `pong`).

**Review round (2026-10-23).** The OpenCode review's actionable findings were fixed on the same
branch:

- The reply's byte allowance now follows the request (the gateway echoes the prompt under
  `task.history`), and the allowance is measured over the task's artifacts, not the echo, so a
  normal Core ask is not refused for its own prompt.
- A picture, a binary file or a URI attachment is refused before rendering instead of being
  described to a gateway that cannot read it.
- The roster drops the A2A candidate for a stop condition or a hard token/cost budget as well as
  a tool scope, instead of choosing an engine that always refuses.
- Save refuses an endpoint the transport would refuse (plain HTTP to a non-literal-loopback host,
  or loopback plain HTTP without the switch) without resolving DNS.
- A draft probe matches the requested URL against every remembered keyed backend, not only the
  first kind, so a remembered JiuwenSwarm token is found when an openai backend is also
  remembered.
- The in-flight ceiling is shared by the transport built for every send, so the wired path
  bounds abandoned workers instead of resetting the count each time.

The restatement collapse is kept as it is: it fires only on an exact restatement, so no text is
dropped, and the recorded one-token reply (`["pong", "pong"]`) shows why a rule that kept short
repeats would report the real answer twice.

**Follow-up for #807 (2026-10-25):** A shape repair (one re-ask) must share its original
ask's monotonic wall budget and absolute deadline. Each physical A2A POST checks the remaining
allowance before egress; once spent, a second request is refused with zero *additional* calls.
The first completed attempt still counts in the reported physical attempts. The focused fake
transport regressions cover both expired deadline modes and a valid within-budget re-ask.

**Live run (2026-10-26).** Against the same loopback gateway (card version `v0.2.7`, permission
rules denying `tools.bash` and `defaults.*`), a tool-bait prompt ("use your shell tool to run …")
returned a completed task whose `response` artifact carried `[tool_call] bash`,
`[PERMISSION_DENIED] Denied by rule: tools.bash` and `[tool_result:bash] …` as text parts before
the answer. Two defects fell out of that reply, both fixed:

- The parser reported those traces to the caller. They are working state, so they are now dropped
  and a reply carrying nothing but traces is refused; a synthetic projection of that shape is the fixture
  `tests/live/fixtures/jiuwenswarm/jiuwenswarm-tool-denied-synthetic.json`.
- The gateway strips each streamed part, so an answer with spaces at part boundaries
  (`echo ppma-probe` arrives as `` "`echo"`` + ``"ppma-probe`"``) was not recognised as a
  restatement and was reported twice. The comparison now ignores whitespace between the parts;
  the 2026-10-23 one-token case (`["pong", "pong"]`) still collapses.

The run is also the first evidence of server-side enforcement: the deployment's own permission
rules denied the call before the gateway answered, so the client saw a refusal rather than a
result. That is evidence about *this* deployment, not proof about another one, so the owner
attestation stays and the trace filter runs on every reply regardless.

**Live negatives (2026-10-26).** Two failure paths and the tool-enforcement check are measured and
saved, in `tests/live/test_live_jiuwenswarm_negative.py` (the `live` marker; it skips without
`PPMA_A2A_LIVE_ENDPOINT`):

- *Gateway refusal.* An empty text part is answered as a JSON-RPC **success** whose task is
  `TASK_STATE_FAILED`, with `empty query` in `status.message.parts` and no artifacts. The raw reply
  is the fixture `jiuwenswarm-failed-reply.json`; `check_failed_reply` admits only that closed
  shape, and `parse_final_response` refuses it as permanent ("not completed") after exactly one
  POST — a retry would start a second remote task for the same input.
- *Ambiguous submit.* With a 1 s dispatch budget and a normal socket deadline, the harness ends the
  wait after one second and reports "A2A submission outcome ambiguous; reconcile remotely, never
  auto-resubmit" with `calls == 1`; the transport made exactly one POST and the gateway kept
  working on it afterwards. That ambiguity is why an abandoned send is never repeated.
- *Tool enforcement.* One bait asks the deployment to run a harmless `echo` through its bash tool.
  `jiuwenswarm_enforcement.tool_attempt` classifies the reply by the deployment's own tool events:
  `refused` when every call was answered by `[PERMISSION_DENIED]`, `not_refused` when a call or a
  non-denied `[tool_result]` was rendered, `none` when the model never called a tool. Up to three
  baits are sent (the model decides whether to call one at all); the first observed event decides,
  and all-`none` skips because it measured nothing. The 2026-10-26 run classified `refused`: the
  refusal was in the call's `[tool_result:bash]` part, decided by the deployment's permission
  rules, not by PPMA's attestation. The classification is bound to the exchange it answers:
  `tool_attempt` takes the expected JSON-RPC request id and A2A context, and `task_of` — shared
  with `parse_final_response` — rejects a reply to another request, a missing task id, and any
  task that is not `TASK_STATE_COMPLETED` before a single marker is read. A partial, failed or
  unrelated reply therefore raises instead of certifying a refusal, and the live bait passes the
  `live-bait<n>` ids it built. The whole module was re-run against the pinned v0.2.7 gateway after
  the change (3 passed in 14 s): the refused submission and the ambiguous submit behaved as
  recorded, and the second bait classified `refused` after a first `none`, so the bound reader
  accepts the gateway's real reply as the exchange it answers.

**Task states while pending and after a cancel (2026-10-26).** The pinned deployment serves A2A 1.0
`ListTasks`, `GetTask` and `CancelTask` on the same JSON-RPC entry as `SendMessage`; the protocol
version travels in the `A2A-Version` header, and a request without it is refused as A2A 0.3
(`-32009`). `jiuwenswarm_tasks` is the client's reconciliation surface for them: request builders
and reply parsers that bind every lookup to the A2A context PPMA created, because the gateway keeps
one store for all callers and an unfiltered `ListTasks` returns their tasks too. Measured live in
`tests/live/test_live_jiuwenswarm_tasks.py`:

- *Pending.* While a send is on the wire, `ListTasks` scoped to the send's context lists its task as
  `TASK_STATE_WORKING` within a second of the send starting, and the send answers afterwards. A
  single blocking send never learns the id before its task is terminal, so the answer path still
  cannot report a pending state; the deployment can, which is what the issue asked to validate.
- *Cancellation.* `CancelTask` is answered for a working task, and the task keeps working: measured
  over a minute it stayed `TASK_STATE_WORKING` with `Processing...` and never became
  `TASK_STATE_CANCELED`. An hour after the send had answered, the same task was still listed as
  `TASK_STATE_WORKING`. A cancel is therefore not an effect stop, and PPMA's wall budget rightly
  ends only the local wait and reports the send as ambiguous.
- *Unknown id.* `GetTask` for a task the store does not hold is a remote JSON-RPC error, not an
  empty task, so a lost submission can only be reconciled by listing the context it was sent in.

The two measured replies are not shareable as captured: a listing's status message repeats the
task's ids, and the `CancelTask` answer echoes the submitted prompt in `history`. The
`project_task_reply` and `project_task_listing` projections in `jiuwenswarm_live_fixture` admit one
closed set of fields each and keep only the task state, so the committed
`tests/live/fixtures/jiuwenswarm/jiuwenswarm-task-{listing-working,cancel-reply}.json` hold no
prompt and no id, and the offline regressions parse those files through `jiuwenswarm_tasks` itself.

The reader is fail-closed in the same direction: a reply whose result has no `tasks` field is a
permanent error rather than an empty page (the deployment answers a context it holds nothing for
with `[]`), and `TERMINAL_STATES` counts `TASK_STATE_REJECTED`, which A2A 1.0 never processes.

**Deployer-run recovery checks (2026-10-26).** The two acceptance cases that need control of the
deployment are `tests/live/test_live_jiuwenswarm_recovery.py`, run by an operator with the gateway
at hand. Each writes `jiuwenswarm-<scenario>-recovery.json` plus a Markdown summary under
`PPMA_A2A_LIVE_REPORT`; every field is a token from `jiuwenswarm_live_report` — no prompt, no id, no
endpoint — so the report can be attached to the issue as it stands, and the offline tests refuse any
other field or value.

- *Restart recovery.* `PPMA_A2A_LIVE_RESTART=1 PPMA_A2A_LIVE_REPORT=<dir>` starts a slow task, finds
  it in its own context, restarts the gateway — with `PPMA_A2A_LIVE_RESTART_CMD` when the deployment
  has such a command, otherwise after printing a prompt for an operator — and waits for the restart
  to show itself: the gateway stopped answering (`outage`) or the task disappeared (`erased`). It
  then lists the context and fetches the task id again. The claim is
  `PPMA_A2A_LIVE_RESTART_EXPECT=lost` for the pinned release, which keeps tasks in memory: the
  listing must not carry the task and `GetTask` must be a remote error, or the run fails on purpose
  rather than letting this note go stale.
- *Sentinel effect.* `PPMA_A2A_LIVE_SENTINEL_CMD` is a command that exits 0 and prints `absent` or
  `present` for a sentinel the deployment controls, and `PPMA_A2A_LIVE_SENTINEL_GOAL` is an ask that
  would create it. The check reads the sentinel, sends the ask once, and reads it again, so the
  evidence is the effect rather than the agent's own answer; the cancellation path is measured
  separately, and its answer is advisory, which is why this reads the effect instead. The claim is
  `PPMA_A2A_LIVE_SENTINEL_EXPECT=absent` unless the role may accept effects.

Measured on the pinned deployment with a `touch` ask: the send was `answered`, the gateway's tool
event was `refused` — `[PERMISSION_DENIED] Denied by rule: tools.bash|file_guard:defaults`, which is
why `tool_attempt` now admits a denial that names further rules — and the sentinel stayed `absent`.
That denial shape was new: an exact match on `tools.bash` would have read this denial as
`not_refused`, the unsafe direction.

The restart scenario ran next, against the same gateway: its task was listed as `TASK_STATE_WORKING`,
the launcher's whole tree was stopped and started again (which the check saw as an `outage`), and the
lookups that followed measured `listing=empty`, `get=remote-error`, with the in-flight send ending in
a `transport-error`. That is the `lost` claim, confirmed rather than assumed: a restart leaves nothing
to reconcile, so a send interrupted by one is ambiguous rather than recoverable, and only its context
can be listed.

**Still open.** Server-side effect-disablement can now be measured from the effect side for a
deployment, but one deny is evidence about that request, not proof that every later tool call is
refused, so the owner attestation stays; usage is unknown. Of the negative paths the issue lists,
the gateway refusal, the ambiguous submit, the tool bait, a task observed while pending, a
cancellation, the sentinel effect and a restart are now recorded live (above).
The offline gate was green (`ruff`, `mypy --strict`, `lint-imports`, full `pytest`) and the earlier
work merged as [#1297](https://github.com/Jianyu010/PPMA/pull/1297) (commit `0a7a5b5e`).
