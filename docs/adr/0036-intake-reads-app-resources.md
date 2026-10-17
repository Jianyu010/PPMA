# ADR-0036: Intake reads an event's app resources before asking the model

- Status: Accepted (owner, 2026-10-18)
- Date: 2026-10-18
- Issues: #535; Jianyu010/ppma-health-suite#206 (Diet names its photo by reference)
- Amends: ADR-0026 (the Ingestor commits entries and the skeleton only)

## Context

Apps report raw artifacts by reference: an event names `{app}://…` in `resources` and the app
serves the bytes through `resources.read` (the suite's invariant 5, "raw by reference"). A meal
photo is `diet://photo/<id>`. PPMA's intake never reads such a resource. The Ingestor makes an
`Attachment` of it, but the adapters inline only `data:` and `files://`, so the model receives
the URI as a string and never sees the picture. Meanwhile the app's own reading (items, kcal) is
all PPMA learns, and a request routed to an image-capable agent for that picture gets no image.

`resources.read` exists on the north contract, `effect: none` and always auto-executed; its
answer arrives as a `command.outcome` (`ResourcesReadResult{text | url, mime_type}`). Today only the
Commander issues commands, and nothing holds an event while an answer is awaited.

Alternatives considered:

- **Inline the bytes in the event** (`data:` URI). Simple, but breaks "raw by reference", grows
  every outbox and ledger by the photo's size, and makes each app decide what a model needs.
  Rejected by the owner (2026-10-18).
- **Read the resource outside the ledger** (a direct call from the Core into the app). Apps have no
  inbound API (invariant 1: commands go out on the app's stream). It would also be a read with no
  record. Rejected.
- **Let the Commander read it on a later wake.** The Commander can already issue
  `resources.read`, but its answer only reaches the Commander as JSON on a work record, never the
  intake that would learn from the picture, and it costs a model call to decide to read.

## Decision

1. **Intake may read the event's own resources.** Before the gate, when an app event names
   resources of its *own* app (`{source.app}://…`) whose media type a model reads (`image/*`,
   `application/pdf`, from the event's `ResourceRef.mime_type`, else the manifest's
   `ResourceDecl`), the Core commits one decision with:
   - one `resources.read` command per resource to that app (at most 4 per event), issued like any
     command (calibrated, with an expiry timer), with a deadline of 2 minutes, not the 24 h default
     (an app that does not answer must not hold the event for a day);
   - an **intake hold** `intake/held/<event_id>` naming each read.

   No model is asked, and no work record is written: the Commander does not see these reads. This
   is the one command intake issues; every other command stays the Commander's.
2. **An answer is stored, not ingested.** A read's `command.outcome` is recorded like a query's
   answer (#297: no model). Its `result.text` is decoded as base64 when the media type is
   binary, up to 20 MB (the agents' inline limit), and kept in the file store, content-addressed
   (`files://sha256/<hex>`). The hold records the stored file, or why the read gave nothing
   (`failed`, a `url` result, too large, undecodable).
3. **Silence ends the wait.** A read's expiry (ADR-0011) records `no_outcome` and marks the read
   `silent` on the hold; the Commander is not woken.
4. **Resume once.** When every read of a hold is answered, failed or silent, the same commit
   schedules a resume timer due now (`intake_resume:<event_id>`). The timer runs the event's normal
   intake (gate, extract, jurisdiction) with each read resource re-pointed to its stored
   `files://` URI (the original URI stays in its name). A resource that gave nothing keeps its
   reference, and the model sees only the reference, as before this ADR. The resume commit deletes
   the hold. Because it is a committed timer, a restart between the last answer and the resume
   loses nothing, and the start itself still asks no model (ADR-0031 point 4).
5. **Policy.** The read goes back to the app that owns the resource, which rule 13 always allows.
   The engine check (ADR-0033 decision 6) applies to the resumed ask as to any ask.
6. **Provenance.** The fetch decision names the event and its read commands. The resume decision
   names the event, the hold and the stored files (invariant 9).
7. **The convention for binary answers.** `ResourcesReadResult.text` with a binary `mime_type`
   is base64 (docs/contract.md §8). An explicit `encoding` field may follow as an additive change.

## Consequences

- An event with a picture or PDF from its own app waits for the app's answer before PPMA learns
  from it. Usually that is the app's round trip; at most it is the read's 2-minute deadline plus the grace,
  after which PPMA reads the event without the picture.
- Every such event costs one extra commit (the fetch) and one per answer, all without a model call.
- The file store now holds app pictures as well as imports; ADR-0035's export and backup cover it.
- Not covered: imports (their items already carry `files://`), another app's resources, and the
  Commander re-reading a resource later (it can already issue `resources.read`).
- Spec §6 (intake) and §8 (commands) note the hold. `docs/contract.md` §8 states the base64
  convention.
