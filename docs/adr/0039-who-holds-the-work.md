# ADR-0039: Who holds the work: holders on commitments, claims, and taking open work

- Status: Accepted (owner, 2026-10-19)
- Amended 2026-10-31 (#2109): a claim's race is settled by the app's answer, not by the newest
  command PPMA issued, and a claim whose outcome the app never reported is not a lost one. See
  "Amendment 2" at the end.
- Date: 2026-10-18

## Context

PPMA#718: PPMA can now dispatch missions and act through apps, and it takes on work a person is
already doing or has planned. The owner was working through open issues in a Claude Code session;
PPMA saw the same issues and wanted to dispatch missions on them. PPMA is a silent second brain by
design, so nobody sees it pick work up, and two workers collide.

The collision is not specific to GitHub. Every domain has work someone is responsible for: an
issue, a mail reply the user owes, an item on a shared reminders list, a ticket, a booked slot.
The fix must hold for any app and any model, without the Core knowing what an assignee or a label
is (ADR-0013: no domain modules in PPMA).

Two more forces:

- **Identity.** An app usually acts with the user's credential. PPMA's own change then looks like
  the user's ("assigned to you"), so the app's own view cannot tell "the user is on it" from
  "PPMA is on it". A separate account for PPMA (a machine user, PPMA#126) removes that, but it is
  optional and many apps have no such thing.
- **Delegation.** Whether PPMA may take work nobody holds is the user's choice, not a fact.
  Some users want a delegate that works only on what they hand over; others a teammate that
  picks up open work.
- **PPMA's own initiative must stay free.** Most dispatches are tasks PPMA sets itself: check for
  updates again, look something up, prepare a summary, report back and raise a feed item only
  when it is worth the user's attention. A single question ("anything actionable?") can rightly
  become a standing chain of such tasks. Calibrated confidence against the app's execution policy
  already decides whether a command runs or is asked (invariant 10, ADR-0011); this ADR must not
  turn that into "every task needs the user's approval". Only acting on a piece of work an app
  posts and someone may own (an issue, a ticket, a shared task) is one step further and needs a
  more careful gate.

Alternatives considered:

- (a) **App-specific checks in the Commander** ("skip issues with an assignee or
  `status/claimed`"): noise for every other app, and exactly the domain logic ADR-0013 rules out.
- (b) **Suite-guide prose** ("check whether someone holds it first"): not a guarantee; prose
  failed the same way in PPMA#262 (ADR-0032).
- (c) **Let the extractor infer the holder from event text**: a model guess would then decide
  whether PPMA may take work. Like `origin: app` (PPMA#139), permission must come from a typed,
  authenticated fact, not from a model.
- (d) **A global "me or a third person" mode**: it mixes identity (what the app can show) with
  delegation (what the user allows), and it says nothing about soft signals.

## Decision

1. **Holders are typed app facts.** A standard event `app.holder` (reserved `app.*`, beside
   `app.status`) reports who holds one piece of the app's work:

   | Field | Meaning |
   |---|---|
   | `work` | the work's URI in the app (`code://github/Jianyu010/PPMA/issues/718`) |
   | `title` | human-readable, optional |
   | `holder` | `user`, `ppma`, `other`, `none` or `unknown` (extensible, ADR-0024; unknown values read as `unknown`) |
   | `strength` | `hard` (formally held) or `soft` (recent activity only); default `hard` |
   | `who` | for `other`: a display name, kept as a fact, optional |
   | `offered` | the user handed this work to PPMA in the app (`true`/`false`), default `false` |
   | `closed` | the work is finished or abandoned, default `false` |
   | `until` | for `soft`: when the signal lapses, optional |
   | `since` | when the current hold began in the app, optional, informational (point 2 says how the Core tells a new hold) |

   The app maps its domain onto these values; the Core never learns the domain. The authenticated
   source app is authoritative only for its own `work` URIs.

2. **The Core keeps the holder on a `commitment`, model-free.** Intake of `app.holder` asks no
   model: it finds or creates the `commitment` entry whose identity is `(source app, work)`
   (identity hint gains `work`) and sets its `holder` record (holder, strength, who, offered,
   until, the event's id), the Core's own `held_since` (when the Core first saw the current
   `(holder, who, strength)`, or the app's earlier `since`; a report with the same triple keeps
   it, a different one resets it, so a refresh is never a new hold, whatever the app sends,
   while the same holder moving from `soft` to `hard` is a new hold and resets it) and, apart from the app's facts, the Core's own `handover` (what handed
   the work to PPMA, point 5: the `user.request` or answer id, or the `offered` event's). `closed: true` retires the entry. The holder is Core state: the
   extractor cannot set or change it, and it is rendered on the surface with the commitment, so
   the Commander sees it. `unknown`, and a `soft` hold past its `until`, read as `unknown`.

3. **PPMA knows its own holds by causation, not by account.** An `app.holder` whose
   `causation_id` names a PPMA claim command reads as `holder: ppma`, whatever the `holder`
   field says. So the app needs no separate account for PPMA: with the user's credential, the
   app reports the change PPMA's claim made, with that command's id as `causation_id` (as
   connectors already do for their own writes, e.g. `eventkit`), and the Core attributes it. An app
   that does run PPMA under its own account may also report `ppma` directly.

4. **Scope: work that carries a holder, nothing else.** Rule 15 binds only to commitments that
   carry an app-reported holder. An app that adopts `app.holder` reports every open piece of work
   it wants gated, `holder: none` included: work it never reports has no holder and is not gated,
   exactly as before this ADR. A dispatch or command PPMA decides for itself that binds no such
   commitment (a check, a lookup, a summary, a follow-up on its own earlier work) is outside it:
   confidence and the execution policy decide, as today, with no extra ask.

5. **Fixed Core rule 15: PPMA does not do work someone else holds.** A command, dispatch or plan
   effect step bound to a `commitment` (`about`, `premises`, a dispatch's `sources`, or a `work`
   URI named in its args or resources) is checked against the holder:

   | Holder | Outcome |
   |---|---|
   | `ppma` (any strength) | allowed |
   | `user`, `hard` | withheld as unmet, with the holder named (not a failure); after a hand-over, allowed through a claim |
   | `user`, `soft` | withheld until the user answers a `ui.ask` ("you seem to be on X: shall PPMA take it?"); after a hand-over (a yes included), allowed through a claim |
   | `other`, `hard` | withheld as unmet, with the holder named; a hand-over does not change it (the user cannot give away someone else's work; the app settles a reassignment) |
   | `other`, `soft` | treated as `none` (next row), `take_open` included: someone's recent activity is not a hold, and the claim's re-read settles a real one |
   | `none` or `unknown` | allowed through a claim (point 6) when `take_open` (point 7) allows it, or after a hand-over; otherwise withheld |

   A **hand-over** is the user giving this work to PPMA: `offered: true` in the app, a
   `user.request` naming it, or a yes to rule 15's ask. It applies under either policy and is
   recorded as the holder record's `handover` (point 2). Each `app.holder` states the work's whole
   current state, so a hand-over from `offered` lasts only while the app keeps reporting
   `offered: true`. One from a `user.request` or an answer is not cleared by a routine holder
   refresh. It ends on a typed fact only:
   - the app reports a `hard` hold whose `held_since` (point 2) is after the hand-over and that
     PPMA's claim did not cause (the user, or someone else, took the work in the app); a refresh
     of the hold the hand-over was given over keeps its `held_since` and changes nothing;
   - the commitment is closed, or PPMA releases the work (point 6).

   The user's words reach the Commander, which may decide to release (an ordinary `release`
   command, so a typed fact again). A model can thus only narrow PPMA's permission, never widen
   it or end it by a guess at the holder record.

   The claim is the careful gate, and it is an ordinary command: its calibrated confidence
   against the app's threshold for the claim tool decides whether it runs or the user is asked.
   The Core forces an ask only for the `soft` row, where the user is probably already on it.

   Commands whose tool declares `holding: claim` or `holding: release` (point 6) are the
   mechanism of this rule and are never checked by it; they are issued only on an allowed path
   above. `ui.*` commands and tools with `effect: none` are never checked: telling, asking and reading
   are always allowed. A hold is recorded (a `holder_hold` basis ref, readable through `explain`)
   but adds no Core notice: someone else doing their own work is not news, and whether to tell
   the user stays the Commander's call, as for any feed item.

6. **Claims and releases are tools tagged in the manifest.** `ToolDecl` gains an optional
   `holding: claim | release`. When PPMA takes a commitment of an app that declares a `claim`
   tool for it:
   - the Core issues the claim command first and records the dispatch or effect as unmet until
     its outcome arrives (the #252 mechanism);
   - `executed` sets the holder to `ppma` (also confirmed later by point 3) and the work starts;
   - `rejected` or `failed` means someone else got there first or the app refused: the work is
     not started and the Commander wakes with the outcome.

   The race (two workers claiming at once) is the app's to settle: the app decides whether a
   claim won and answers the outcome. An app with no `claim` tool gets an internal claim only
   (holder `ppma` committed by the Core), and the user is told the work was taken.
   When PPMA's work on a commitment ends `failed` or `cancelled`, or the Commander drops it, the
   Core issues the app's `release` tool and sets the holder back to `none`. The Core records the
   claim command's id as released, so a later `app.holder` caused by that claim no longer reads
   as `ppma` (point 3) but as the `holder` the app reports, or `none` when the app reports
   `ppma`. An app that declares a `claim` tool should declare a `release` tool; when it has
   none, the app still shows PPMA's claim, and the Core tells the user once that it let go of
   the work so the claim can be removed by hand.

7. **Taking open work is a per-app policy of the space.** `take_open` is `false` (delegate) or
   `true` (teammate), set by the owner on an owner-only route, per app in a space:
   - **teammate** (default): PPMA may claim `none` and `unknown` work; whether a claim runs or is
     asked is the claim command's confidence against the app's threshold;
   - **delegate**: PPMA works on app work only when it was handed over: `offered: true`, the
     user's request (`user.request` naming it), or a yes to rule 15's ask.

   Teammate is the default because the claim is already gated and visible; an app that wants
   claims asked by default sets a high threshold on its claim tool. A manifest's optional
   `acts_as` is `user` (default) or `own_account` (PPMA has its own identity in the app); it only
   changes how PPMA's claims appear and is shown to the owner. An owner-pinned value is never changed by a default or by learning
   (invariant 11). The GUI states, per linked app, how PPMA appears there and which policy holds.

8. **Contract (additive, minor bump).** `app.holder`, `ToolDecl.holding`, `Manifest.acts_as`, and
   the owner route for `take_open` are new and optional. Apps that report no holders are not
   affected: rule 15 binds only to commitments that carry a holder.

## Consequences

- PPMA#718's collision stops on every app that reports holders, without a line of domain logic
  in the Core or a guide sentence. The same rule covers mail ("you already replied"), shared
  lists ("Lin has it") and tickets.
- Holders are app-authoritative and model-free, so a model cannot hand PPMA permission to take
  work. Rule 15 depends on binding: a dispatch that names the work only in prose is not checked.
  Matching `work` URIs in args and resources narrows that gap; the decide framing asks the
  Commander to bind the commitment it acts on.
- Identity needs no setting. One credential works through causation (point 3). A second account
  (#126) only changes what other people see and the default policy.
- PPMA's work on app-posted work becomes visible: a claim is an ordinary command with an outcome,
  so under the app's execution policy the user may be asked "PPMA wants to claim X" before it
  happens. PPMA's self-set tasks are not slowed: they bind no holder and are not checked.
- The user's own sessions are covered only through what the apps sense (an assignment, a claim
  label, a branch named for the work). A hook in the user's coding agent that reports "the user
  started on X" would be a stronger `soft` signal; it is left to the connector.
- Open questions for review: whether an effect that only assists the holder (a draft visible only
  to the user, on work the user holds) should pass rule 15; how long a default soft hold lasts when
  the app gives no `until`; whether a claim PPMA has not worked on for a while should be released
  on its own.
- Enforced, once built, by the `app.holder` intake path, `core/commander/assemble.py` (rule 15
  beside rules 12 and 13) and system tests for each row of the point 5 table, plus one
  showing a self-set dispatch with no holder runs unchanged.

## Example (non-normative): the `code` connector

| GitHub | `app.holder` |
|---|---|
| assigned to the linked login, or `status/claimed` by the user | `user`, `hard` |
| assigned to someone else, or an open PR by someone else that closes it | `other`, `hard`, `who` |
| a local branch or worktree named for the issue (reflog), a recent comment by the user | `user`, `soft`, `until` +24 h |
| no assignee, no claim | `none` |
| label `agent/ok` (LABELING.md) | `offered: true` |
| closed | `closed: true` |
| PPMA's claim: self-assign (own account) or `status/claimed` + a marked comment (shared credential) | `causation_id` = the claim command |

`claim_issue` (`holding: claim`, a high threshold such as 0.8, so a less confident claim is
asked) settles the race by re-reading the issue after its write: the
earliest claim wins and the loser answers `rejected`. `release_claim` (`holding: release`)
removes PPMA's claim. With the owner's token only, the connector's `acts_as` is `user`; with a
separate PPMA account (#126) it is `own_account`.

## Amendment 1 (2026-10-22, owner, #1107): a report that nobody holds the work is a bare hold

On 2026-10-22 the Gmail connector (#1007) reported every open inbox thread as `holder: none`.
Each report created an external commitment, which put 636 threads (46% of the owner's surface,
135k tokens) in front of every jurisdiction and decide ask. A report that nobody holds a piece of
work says nothing PPMA knows or has to do, only that the work is open. So:

- The commitment a `holder: none` (or `unknown`) report creates is a **bare hold** as long as
  nothing else is true of it. Nothing else is true when no event other than `app.holder` shaped
  it, nobody holds it, it was not offered or handed over, PPMA has no claim on it, it has no
  links, and no command or dispatch is open on it (a plan alone does not count, since the
  Ingestor and the Commander must agree). A bare hold stays **active**, so rule 15 (point 5) still binds and gates any effect that
  names the work, and claims it first. But it is on **no surface**: no ask renders it, it wakes
  no one, and trimming never sees it.
- It comes to the surface as soon as anything else is true. Usually that is an ordinary event
  about the work (a mail in the thread, `code.issue_opened`): its record names the work's URI and
  reinforces the held entry. Other paths are a holder, an offer or a hand-over, and PPMA's own
  claim.
- Enforced by `core/surface/render.py` (`is_bare_hold`, `on_surface`, used by `split`, the gate's
  slice and trimming) and `tests/api/test_holding.py`
  (`test_an_unheld_report_is_a_bare_hold_off_every_surface_but_still_gated`).

## Amendment 2 (2026-10-31, #2109): the app settles the claim's race, and an unconfirmed claim is not a loss

Point 6 says the race is the app's to settle and that `rejected` or `failed` means PPMA did not
get the work. The #2106 session showed both halves of that need qualifying.

- **A claim in flight is a set, not one id.** Rule 15 wants a claim only when none is in flight,
  but a command already issued cannot be recalled, and a second one can reach the app before the
  first answers. The app settles such a race with the claim it actually made — the earliest one
  (point 6) — so the Core keeps every claim command for the work that may still be in force
  (`Hold.claims`, bounded: the earliest is always kept, since that is the one the app settles
  with) and reads a report caused by any of them as `ppma` (point 3). When the app names one,
  that is the claim in force: the Core records it as `claim`, whatever it issued last, and the
  other attempts stay recorded until they are released.
  Before this, issuing a second claim made the app's report of the claim it did make name a
  command the Core had dropped, so the report read as the `user`'s hold and cleared PPMA's won
  claim — and the work was claimed again, failed, and the model reported stale blockers.
- **A claim the app never answered is not a lost one.** `executed` or `modified` wins and
  `rejected` loses, as point 6 says. `failed` — the handler could not run or could not say what
  it wrote — proves nothing about who holds the work: it leaves no claim state, keeps the attempt
  among the claims that may be in force, and lets rule 15 claim again. Rule 15 waits out
  `CLAIM_RETRY` (15 minutes) before it does, holding the work and refusing a repeat claim
  proposal meanwhile: an attempt that is tried again on every wake would hammer a failing app
  once per wake, a model call each time. The wait is measured from when the app's failure is
  recorded, so a late outcome is not followed by an immediate claim, and it never takes back a
  win the app already reported as caused by that command. The app's
  next `app.holder` settles it: caused by the attempt, it is PPMA's win; naming another holder,
  it ends the attempt (the work is free to claim again at once, since the app just said what is
  there). `expired` and `dismissed` stay losses: the command never ran and nobody handed the work
  over.
- Enforced by `core/surface/holding.py` (`claimed`, `claim_answered`, `attribute`,
  `apply_report`, `released`), `core/ingestor/holding.py` (`_claim_result`),
  `core/commander/holding.py` (`CLAIM_RETRY`, `Rule15._one`) and
  `tests/core/surface/test_holding.py`, `tests/core/commander/test_rule15.py`, with the
  end-to-end path in `tests/api/test_holding.py`
  (`test_an_unconfirmed_claim_is_not_recorded_as_a_lost_one`).
