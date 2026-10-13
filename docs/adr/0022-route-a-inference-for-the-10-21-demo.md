# ADR-0022: Route A inference for the Wed 2026-10-21 demo

- Status: Accepted
- Date: 2026-10-13
- Related: ADR-0006 (calibrated confidence), ADR-0008 (ports and adapters), ADR-0009 (one
  Deliberation core), ADR-0013 (no domain modules)

## Context
The demo moved to Wed 2026-10-21 and runs on real model calls at the south ports (rung 1,
minimal): one model answers `extract`, `generate`, `decide` and the `Harness`. There is no
System-1/System-2 split yet. The owner fixed the five decisions below on 2026-10-13 (issues
PPMA#78, #107, #108, #134). The fixture-backed demo inference stays as the fallback. This ADR
records the decisions so the build and the showing follow them.

## Decision

### 1. Engine (PPMA#78)
One **OpenAI-compatible chat-completions adapter** answers every PPMA model question: `extract`,
`generate`, `decide` and the `Harness` (one bounded model call per dispatch). The model is
configurable; the default is `DeepSeek-V4.1-Flash` on the csi gateway. PPMA runs on the owner's
Mac and reaches the gateway through a loopback relay on hp-laptop (`~/bin/csi-relay`,
127.0.0.1:18081, which adds the API key) over an ssh port forward; the base URL is
`http://127.0.0.1:18081/v1` with no key.

This is **one adapter behind the existing ports, with no port-shape change (ADR-0008)**. The
agent-CLI variant in #78's original text is **not** used for 10-21.

*Why:* one adapter is days of work, four engine adapters are not; the ports were built exactly so
the engine can be swapped (ADR-0008).

*Consequences:* swapping the engine is one adapter plus config, no core change. The relay and ssh
forward are presentation infrastructure, not PPMA. No agent-SDK dependency is needed now.

### 2. What the model chooses (PPMA#107, option a)
The model **proposes** (the intake plan; the action plan with its commands or dispatch). The Core
gates, calibrates and commits, with provenance. Reworded guardrail 2 of #78:

> PPMA never acts on a model answer directly: every proposed command or dispatch passes the Gate
> (manifest, scope, deadline) and calibration, and is committed by the Epistemic Core with
> provenance; Deliberation stays the single reasoning entry point.

Options (b) core enumerates and (c) per category are **considered** and revisited after the demo.

*Why:* the Core's value is memory, gating and accountability, not choice; this keeps it simple.

*Consequences:* #79's scope follows from this. Guardrail 2 is reworded to match. Deliberation
stays the single reasoning entry point (ADR-0009).

### 3. Where the know-how lives (PPMA#108, options a + b)
The cross-app health reasoning is **playbook text in the suite guide**
(`ppma-health-suite/guide/health.md`, suite#120). PPMA loads it with `--suite-guide` and puts it
in the context the model sees. The adapter's prompts are generic task framing (what the task is,
the JSON schema, "follow the suite guide's procedures", "use only tools in the manifests") and
contain **no domain rules**. The hand-written `_demo_*` inference stays as the **test oracle and
the fallback take**. Domain computation stays in the apps: the guide tells the model *when* to ask
an app, never *how* to compute.

Option (c) suite-side adapter package is **considered**.

*Why:* ADR-0013: no domain modules in PPMA; the playbook is memory seeded by a suite guide. A
second suite writes its own guide.

*Consequences:* the guide must exist before a full take is recorded. No health-specific code
enters production PPMA core. `_demo_*` remains for regression and as the fallback.

### 4. Calibration (PPMA#134, option a)
`decide` is answered by the model with `calibrated=False`. Its score is recorded in the decision
basis and **never emitted**. The emitted confidence is a **declared per-command-type prior
supplied by the suite** (`FixedCalibrator`) until outcome-based calibration (PPMA#52) replaces it.
The prior values come from suite config (a TOML file), not from PPMA core code (ADR-0013). They
are declared priors, not learned.

Each prior is the suite's **estimate of P(command correct as issued)** for that command type
(invariant 10), with its basis written next to it: the kind of effect (a query, PPMA's own
reversible block, a notice, an external send that needs consent) and how often such commands were
accepted in the fixture and rehearsal takes. A prior is **never tuned to reach an auto/ask
outcome**: whether a command runs automatically is the app's execution policy (its thresholds,
ADR-0006), which is set separately. Before the take is recorded, the priors are checked against
the rehearsal takes' outcomes (#134); a type the outcomes do not support gets a lower prior, so it
asks, until outcome-based calibration (PPMA#52) replaces the priors. Reworded guardrail 3 of #78:

> `decide` is answered by the model with `calibrated=False`; its score is recorded in the decision
> basis and never emitted; the emitted confidence is a declared per-command-type prior supplied by
> the suite (FixedCalibrator), until outcome-based calibration (PPMA#52) replaces it.

Options (b) outcome-based and (c) prior map plus outcomes are **considered**.

*Why:* honest and simple; invariant 10 forbids passing a raw model self-report to apps.

*Consequences:* the emitted confidence does not move with the situation within a command type.
If a type's declared prior and the app's threshold give a different path from plan §6/§7, the
threshold (policy) or the prior's stated basis is revisited, never the prior alone to force the
path. `mail.send` asks whatever its confidence (requires_confirmation). Learning follows after
the demo. The decision basis shows the raw
score, the calibrator and the result (invariant 9).

### 5. The showing replays a recorded take
A whole S1+S2 take is recorded on the real model into a **cassette**. The meeting **replays** that
cassette; there are no live model calls in the meeting. A replay miss must be **loud** (an ERROR
log line naming the task), never a silent fallback. Presenter inputs must match the recording
exactly. Fallback ladder: the replayed LLM take → a screen capture → the fixture take.

*Why:* recorded runs are reproducible and the meeting cannot depend on the gateway.

*Consequences:* the honesty narration says the model output is real, recorded on the cassette's
recording date, and replayed. Presenter inputs are fixed by the recording.

## Consequences
- Bounded context (PPMA#112) is needed before a full take can be recorded; today each model
  question receives the whole compiled context as JSON.
- The cassette must be recorded after #112 and the guide (suite#120) land.
- The plan doc (`docs/plans/2026-10-09-route-a-health-demo.md`) is updated later in twin PRs; it is
  not edited by this ADR.
