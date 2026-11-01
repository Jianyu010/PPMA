# Architecture Decision Records

Short records of decisions that shape PPMA. **Do not relitigate an accepted ADR in code or PRs.**
To change a decision, add a new ADR that supersedes it and mark the old one `Superseded by ADR-NNNN`.

Format: copy `template.md`, next number, kebab-case title.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-polyrepo-contracts-published-from-ppma.md) | Polyrepo; contracts published from the PPMA repo | Accepted |
| [0002](0002-python-core-stack.md) | Python core stack | Accepted |
| [0003](0003-pydantic-first-contract.md) | Contract authored Pydantic-first | Accepted |
| [0004](0004-events-in-commands-out.md) | North contract: events in, commands out | Accepted |
| [0005](0005-two-sided-mcp.md) | Two-sided MCP: MCP-shaped manifests, own event channel | Accepted |
| [0006](0006-app-side-execution-policy.md) | Execution policy applied by apps; PPMA emits calibrated confidence | Accepted |
| [0007](0007-provenance-internal-rationale-on-wire.md) | Provenance: always internal, rationale on the wire | Accepted |
| [0008](0008-engine-independence-ports-and-adapters.md) | Engine independence via capability ports and adapters | Accepted; amended by 0026 |
| [0009](0009-single-deliberation-core-runtime-lanes.md) | One Deliberation core; queues are Runtime lanes | Accepted; amended by 0026 |
| [0010](0010-ci-equals-make-check.md) | CI runs `make check` and nothing else | Accepted; amended by 0021 |
| [0011](0011-ppma-outputs-decisions-silence-is-a-missing-outcome.md) | PPMA only outputs decisions; silence is the outcome at the deadline | Accepted |
| [0012](0012-one-repo-per-app-suite-apps-independent.md) | One repo per app suite; apps in a suite are independent | Accepted |
| [0013](0013-apps-are-specialists-playbook-is-memory.md) | Apps are domain specialists; the cross-app playbook is memory | Accepted; amended by 0025 |
| [0014](0014-job-renamed-dispatch.md) | "Job" is renamed "dispatch" | Accepted |
| [0015](0015-ts-contracts-not-published-for-now.md) | TS contracts are not published for now | Accepted |
| [0016](0016-memory-model-items-tiers-fixed-shape.md) | Memory model: one item shape, two tiers; the shape is fixed, the policies plug in | Superseded by 0025 |
| [0017](0017-decomposition-memory-categories-and-operations.md) | Decomposition: memory categories and memory operations inside the one Deliberation | Superseded by 0026 |
| [0018](0018-surface-hubs-and-attention.md) | The surface: exposed hubs with memory attached; attention drives proactivity | Superseded by 0025 |
| [0019](0019-intake-and-action-are-separate.md) | Intake and action are separate | Superseded by 0026 |
| [0020](0020-chat-is-an-agents-job.md) | Chat is an agent's job; PPMA is its memory and observes the conversation | Accepted |
| [0021](0021-layered-ci-pr-gate-ready-label-scenarios-nightly.md) | Layered CI: PR gate, `ready` label, scenario gate, nightly | Accepted (as amended 2026-10-16: tier 3 removed; 2026-10-17: automatic ready route and merge, nightly soak, releases; 2026-10-18: stable `ppma-v*` releases; Amendment 5 proposed: green PRs merge without being up to date; Amendment 6: no gate needs `ready`); Amendment 20 accepted 2026-10-29: required coverage, usable rollback and best-verified performance (#2038) |
| [0022](0022-route-a-inference-for-the-10-21-demo.md) | Route A inference for the Wed 2026-10-21 demo | Superseded by 0026 |
| [0023](0023-package-layout-follows-the-component-map.md) | The package layout follows the component map | Accepted |
| [0024](0024-enum-values-are-extensible.md) | Enum values are extensible (tolerant reader covers enum values) | Proposed |
| [0025](0025-entries-and-surfaces-replace-items-and-hubs.md) | Entries and surfaces replace memory items and hubs | Accepted; Amendment 1 accepted (app records stay, #1122; challenged marks, #1143); Amendment 2 accepted (corrections from the GUI, #1032); proposed amendment: [0050](0050-menu-surfaces-and-entry-id-retrieval.md) (fact/act model-facing menus and verified act outcomes) |
| [0026](0026-ingestor-commander-and-ask-replace-deliberation.md) | The Ingestor and the Commander replace Deliberation; `ask` is the one south boundary | Accepted (Amendment 1 proposed: one commit per trigger, #405); proposed amendment: [0050](0050-menu-surfaces-and-entry-id-retrieval.md) (actionable Commander work as acts; bounded Commander NeedMore) |
| [0027](0027-electron-desktop-shell-gui-served-by-ppma.md) | An Electron desktop shell around a GUI that PPMA serves | Accepted |
| [0028](0028-hyperagent-scope-ports-and-failures.md) | HyperAgent: scope, a shared port contract, failures and one retry level | Accepted; amended (Amendment 1: no rate limits) |
| [0029](0029-missions-scope-and-the-harness-edge.md) | Missions: scope, invariant 4 restated, and the Harness edge | Accepted |
| [0030](0030-auth-v0-owner-and-app-tokens.md) | Auth v0: one owner per install, app tokens bound to `source_app` | Accepted |
| [0031](0031-one-real-default-path-and-fake.md) | One real default path and `fake`; the demo profile is removed | Accepted (points 4, 5 Proposed) |
| [0032](0032-responses-ppma-cannot-place.md) | Responses PPMA cannot place, and premises on commands | Accepted |
| [0033](0033-flow-policy-labels-clearances-engine-trust.md) | Flow policy: sensitivity labels, clearances and engine trust | Accepted; Amendments 1–2 accepted, Amendment 3 proposed (retry with less, #447) |
| [0035](0035-personal-data-at-rest.md) | Personal data at rest: backup and export first; the rest when PPMA grows | Accepted; Amendment 1 accepted (a synthetic soak cassette may be published as a CI artifact, 30 days, #900) |
| [0036](0036-intake-reads-app-resources.md) | Intake reads an event's app resources before asking the model | Accepted |
| [0037](0037-standalone-connectors-install-and-login.md) | Standalone connectors: installed on request, kept running by a LaunchAgent | Proposed |
| [0038](0038-the-desktop-app-is-ppmas-voice-on-the-computer.md) | The desktop app is PPMA's voice on the computer; notify retires | Accepted; Amendment 1 accepted (every message to the user reaches the feed, Notification Center and, for a question, the window) |
| [0039](0039-who-holds-the-work.md) | Who holds the work: holders on commitments, claims, and taking open work | Accepted |
| [0040](0040-the-request-box-answers-first-from-memory.md) | The request box answers first from memory; the request is taken in beside it | Accepted |
| [0041](0041-workers-are-checkpoints-with-a-layered-delta-track.md) | Workers are checkpoints with a layered delta track, not live sessions | Accepted |
| [0042](0042-intake-filters-ppma-sets-and-lifts.md) | Intake filters PPMA sets and lifts from what it knows | Accepted (Amendment 1: user's filters; Amendment 2: owner lift) |
| [0044](0044-missions-scoped-routes-and-confirmed-lifecycle.md) | Missions scoped routes, state ownership and confirmed lifecycle | Accepted |
| [0045](0045-execution-policy-defaults.md) | Execution-policy defaults, how thresholds move, and the interruption budget | Accepted |
| [0046](0046-one-item-several-apps-entry-keeps-each-apps-handle.md) | One item, several apps: an entry keeps each app's handle | Accepted |
| [0047](0047-missions-may-run-commands-in-an-approved-checkout.md) | A mission may run commands in an approved checkout, and PPMA collects what it changed | Proposed; Amendment 1 owner-directed (native mission tools, #1466) |
| [0048](0048-internal-profiling-is-a-bounded-local-side-channel.md) | Internal profiling is a bounded local side channel, off by default | Proposed |
| [0049](0049-delivery-is-an-owner-confirmed-target-port.md) | Delivery is an owner-confirmed, recorded step behind a target port | Proposed |
| [0050](0050-menu-surfaces-and-entry-id-retrieval.md) | Menu surfaces, fact/act work and verified act outcomes | Proposed |
| [0051](0051-reviewed-mission-pr-progression.md) | Reviewed repairs advance the same PR with current-head evidence | Proposed |
| [0052](0052-optional-local-model-task-routing.md) | Optional local models, task admission, API-only control and measured performance | Proposed; owner-confirmed operating requirements recorded |
| [0053](0053-withheld-publications-activate-by-owner-policy.md) | A withheld publication is activated by the owner's policy, per target scheme | Proposed |
| [0054](0054-mission-task-owns-status-dispatch-stays.md) | MissionTask owns mission status; DispatchStatus stays the dispatch's own | Proposed (owner decision requested by #1518) |
