# ADR-0040: The request box answers first from memory; the request is taken in beside it

- Status: Accepted (owner, 2026-10-18)
- Date: 2026-10-18
- Amends: ADR-0020 decision 5 and its "deprecate `/converse`" consequence, for PPMA's own app only

## Context

PPMA's own app has one box, *Ask PPMA to do something…* (#653). The box posts the owner's text
as a `user.request` from the built-in `inbox` app. A `user.request` goes through intake (extract,
then jurisdiction), and then a Commander wake (`command.decide`). That makes three sequential
model calls, made under the space's ingest lock, before anything user-facing can come back.

#662 is the result. The owner asked "what do you know about me" and expected an answer from
PPMA's memory. Nothing came for five minutes:
- The request waited behind an import on the ingest lock (fixed in #720 and in this change).
- The Commander only decides commands, so the best a question could get was rule 2's
  acknowledgement.

The owner asked for "two paths underneath a unified entrance".

ADR-0020 says chat is an external agent's job, that PPMA never replies in chat (decision 5), and
that `/converse` will be deprecated. That ADR is about a chat loop, an open-ended dialogue, and
the duplicate effects it would cause. A one-shot answer to the owner, in PPMA's own app, from what
PPMA already holds, is neither. Converse (v0) is already that shape: one text ask over the
external surface, no ingest lock, no state change except its decision record (with the reply,
the `converse` turn ref, cost and model), and an `explain` like any decision.

Alternatives considered (the #662 investigation):
- **A classifier in front** (a question goes to converse, a request to intake). This costs one
  extra model call on every input. With a CLI engine that is tens of seconds. It also misroutes
  silently: a request taken as a question is never done.
- **Two explicit modes** ("Ask" / "Do"). No extra calls and no misroutes, but the owner has to
  choose every time, and mixed inputs don't fit.
- **An external agent via recall (ADR-0020 as written).** This is the long-term answer for real
  chat and for work on local files. It does not fix the box in PPMA's own app.

## Decision

1. **One box, two paths in parallel.** Everything typed into the request box is recorded as a
   `user.request` from `inbox`, unchanged. It is the one ingestion path, intake and the Commander
   still decide and act, and nothing needs a click. At the same time, the inbox asks the same text
   as a **converse turn** (task `converse.reply`, interactive lane, no ingest lock). That is one
   model call over the external surface, with a framing that knows the words also went to PPMA
   as a request: answer a question; for a request, say what bears on it and never claim or
   promise it is done.
2. **The answer is shown in the feed** as an `answer` item tied to its request, with *Why?*
   (the converse decision: its turn, cost and model refs). It is not a command and is not
   delivered to any other app.
3. **Rule 2 in the PPMA inbox is met by that answer.** For a `user.request` from `inbox` in
   the owner's space, the Core adds no acknowledgement of its own. Other apps keep rule 2's Core
   `ui.notify`.
4. **Converse stays answer-only.** It changes no entry, issues no command and starts no mission.
   Acting stays the Commander's job, on the `user.request`.
5. ADR-0020's other decisions stand. External agents use PPMA as memory through recall, and an
   agent's turns are observation, never a `user.request`. Within ADR-0020, `/converse` is
   deprecated only as a chat surface for other apps.

## Consequences

- A question costs one model call to answer, typically seconds. Every request costs that one
  extra call too, made in parallel, so it never delays the action path.
- What the user typed is recorded twice on the ledger: the `user.request`, and the `converse.turn`
  the converse path records. Both carry the same correlation id (the request's id).
- The answer sees only the external surface: no open work, no pending commands. It can say what
  PPMA knows, not what it is about to do. *Work at hand* shows the request while PPMA is on it.
- If the converse ask fails, the answer says so ("could not answer here"), and the request still
  goes through. If the engine is not cleared for the surface's labels (ADR-0033), the answer says
  that too: converse stamps every sensitive label.
- No contract change: the feed's `request` and `answer` items are local GUI routes.
