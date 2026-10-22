# ADR-0042: Intake filters PPMA sets and lifts from what it knows

- Status: Accepted (owner, 2026-10-21, #952)
- Date: 2026-10-21

## Context

Every app event that reaches the Ingestor costs a gate ask (`ingest.gate`), and most events are
irrelevant most of the time: newsletters and promotions, CI results, branch switches. On the live
install apps send 50–150 events an hour and `ingest.gate` was 69% of all input tokens (#950).
#950 makes each gate call cheaper; this decision removes calls.

A static drop list is wrong. Whether promotions matter depends on what PPMA knows: a user focused
on one repository wants almost no mail, but once a shopping day is on the calendar the shop's
discounts are worth reading. So the filter has to be PPMA's own, earned and lifted from its
knowledge (#952, owner 2026-10-20 and 2026-10-21). The notification level is not the place: PPMA
already keeps noise from the user there. This is the entrance: a filtered event causes no model
call at all.

Alternatives considered: a preset rule list per app (rejected: static, and a preset is a
guess, not something PPMA saw); letting the gate keep a cheap cache of its own verdicts (rejected:
no reason, no provenance, nothing for the Commander to lift on new knowledge); filtering in the
connectors (rejected: invariant 1, apps report facts and PPMA decides).

## Decision

1. **A filter is a state record the Commander commits**, never configuration:
   `filters/active/<filter_id>` holds the pattern it matches (`match`), finer patterns it lets
   through (`except`), the `reason`, the entries the reason rests on (`about`), its **root**, and,
   once lifted, when, by which decision, why, and which held events the lift released. The
   records live under `filters/`, which no surface trigger or memory view matches.

2. **Patterns are derived without a model** (`core/filters.py` `patterns_of`): `app:type`, and
   `app:type|<field>=<value>` for each grouping field the payload carries: `sender` and
   `sender_domain` (a `From`-like address), `list` (List-Id), each `label`, `repo`, `kind`. The
   vocabulary says how events are grouped, never which groups are noise. Only an app's own facts
   are filterable: `user.*`, every standard type (`command.outcome`, `import.*`, …), and events of
   `ppma`, `inbox` and the importer always reach the Core (spec §14 rule 1).

3. **A filter rests on what the gate said** (the root). Every gate verdict a commit records is
   counted against the event's patterns in that same commit (`filters/patterns/<pattern>`:
   noise, digest; `core/facade/filtering.py` `gate_tally`). An install is accepted only when the
   pattern, minus its exceptions, has at least `ROOT_NOISE` (20) noise verdicts at a share of at
   least `ROOT_SHARE` (90%); otherwise it is unmet with the reason. There is no preset filter and
   no way to install one PPMA has not earned.

4. **The Commander decides, on its ordinary wake.** It answers `filters[]` (`install`, `lift`)
   beside `plans[]` (`core/commander/filter_ops.py`). It reads two small blocks only when the space
   has any: `FILTERS` (each active filter, what it held, its probes, and the gate's verdicts on its
   pattern since install) and `NOISE_PATTERNS` (at most five rooted patterns no filter covers, each
   with the finer patterns the gate digested, so `except` can keep them). The framing gains one
   line then; a space without filters asks exactly as before. Two wake kinds bring the decision to
   it: `noise_pattern` when a pattern has just earned a root no filter covers (one such wake a day
   at most), and `filter_probe` when the gate digests an event an active filter matches. Both are
   housekeeping, so the Quiet proactivity level lets them through; Off does not. An early (fast)
   wake never changes a filter.

5. **The Runtime applies filters before any model call** (`runtime/filter.py`). The doorbell, and
   recovery's re-route of unhandled events, screen every app event routed to the background lane:
   when an active filter matches, the Core records the hold (`Core.hold`: a decision naming the
   filter and its reason, triggered by the event, and the filter's `filters/held/<id>` tally with
   the newest 50 held event ids) and the event is not queued. The event stays in the ledger;
   `explain` on it reads the filter and its reason.

6. **Filters keep being tested.** One match in `PROBE_EVERY` (25) is the filter's probe: it goes
   to the gate as usual, and is counted under a trigger that is not the event's, so recovery still
   owes it. A digested probe wakes the Commander (point 4).

7. **Lifting re-reads a bounded backlog.** A lift may set `reread` (at most 50): the newest held
   events are queued again as ordinary background events once the lift commits. The lifted
   record names them (`released`), and recovery owes every released event that has no progress
   record yet, so a crash between the lift and the re-read loses nothing. The gate's context then
   carries `FILTERS` too: one row per active filter and per filter lifted in the last 7 days, with
   `lifted_because`, so a re-read event is judged in light of why it is let in. That row is the
   filter's mark on intake; it never reaches extract, jurisdiction or the surface. Rule 13 holds:
   the rows name senders and labels of an app's events, so the gate's and the Commander's asks
   carry that app's sensitivity labels.

8. **Answers to the issue's open questions.** Who sets a filter: the Commander, on its wakes
   (point 4); the periodic review is the probe, not a timer. How new knowledge reaches a filter:
   `FILTERS` is on every decide ask of the space, so any surface change the Commander wakes for
   (a calendar entry, a request) can lift it; no scope-to-entry matching is needed. The re-read
   budget: at most 50 per lift, newest first. Re-read of refused events (#560) is a different path:
   those events failed an engine clearance and are owed by the owner's request; held events were
   judged, by pattern, not worth a call. The user's control: the owner sees every filter at
   `GET /_local/filters` (pattern, reason, root, what it held) and lifts one by saying so (a
   request wakes the Commander, which reads `FILTERS`). An owner pin on a filter (invariant 11
   style) is not part of v0; a filter the owner wants gone is lifted by the Commander on request.

## Consequences

- An event a filter holds costs one small state commit and no model call. The gate's own cost per
  call is #950's concern; batching held events through the gate on a lift is #950's follow-up.
- Every gate verdict now stays on its event's progress record (`GateCheckpoint.patterns`), not
  only a fast branch's; `resumable` still only owes a fast branch's work.
- A filter may hold back an event that would have mattered. The bounds are the root (20 noise
  verdicts at 90%), the probe (1 in 25), the exceptions, and the 7-day `FILTERS` row on the gate.
- Batch intake (`import.*` sessions) is not filtered: an import is read in chunks, with no gate
  per event.
- Tallies grow with distinct senders; they are small records, and pruning them is future work if
  a space shows it matters.

## Amendment 1 (2026-10-22, PPMA#1116)

- Status: Accepted (owner, 2026-10-22, #1116: "the Core installs a real pipeline filter (ADR-0042
  intake filters …) … pinned as user-set (invariant 11)")

**Why.** The owner asked PPMA "stop paying attention to regular PRs and Issue updates. Only tell
me if a nightly run fails". PPMA answered "Noted" and changed nothing: point 3 lets a filter rest
only on the gate's noise verdicts, so a request had no state to change, and the PR notices went on.
A user's standing request is better ground than any root, and it is theirs, not learned.

1. **A user's filter.** On a wake that carries the user's own words (`user_request` or `answer`),
   the Commander may answer `filters[]` op `install` with `requested: true`. The Core installs it
   with no root (`root: null`, `set_by: user`). Its `match` need not have been seen yet, and may
   name every type of an app (`code:*`); an exception may too (`code:*|label=nightly-failure`),
   and needs to be of the same app and narrower than the match: an exception that covers every
   event of the match (`code:*` under `code:code.pr_updated`) would leave a filter that holds
   nothing, so it is unmet (#1130). Every other check stands: a well-formed pattern, an app's
   own facts only (point 2), one filter per pattern. A `requested` install on any other wake is
   unmet.
2. **Pinned (invariant 11).** A lift of a user's filter is accepted only on a wake that carries
   the user's own words; on a `noise_pattern`, `filter_probe` or any other wake it is unmet with
   the reason. It has no probe (point 6): the user asked not to hear of those events, so none goes
   to the gate, and the gate's verdicts never wake the Commander over it. The Runtime consults a
   user's filter before any learned one, so an overlapping learned filter's probe never lets
   such an event through.
3. **The Core says what it set.** When a user's filter is installed or lifted, the Core adds its
   own `ui.notify` to the app the request came in (the inbox otherwise): what PPMA will no longer
   tell the user about, what it still will, the filter's id, and that asking lifts it. It goes out
   after the rule 2 repeat check, so the Core's exact words are never dropped as a repeat. An early
   (fast) wake changes no filter, so it drops that notice too.
4. **Known everywhere it is read.** The record (`filters/active/<id>`, `set_by: user`) is the one
   copy: the Runtime holds by it, the Commander's `FILTERS` rows show it with `set_by: user` and
   `pinned: true`, the gate's rows with `set_by: user`, `explain` on a held event names it, and
   `GET /_local/filters` lists it. Installing, lifting and narrowing go through `filters[]` and the
   Committer only.
5. **Facts to group by.** The `code` connector's events carry the item's `labels`, so a nightly
   failure issue (`nightly-failure`) is a pattern of its own.

Point 8's "an owner pin on a filter is not part of v0" is superseded for filters the user asks for;
a learned filter is still lifted by the Commander on its own wakes.

## Amendment 2 (2026-10-22, PPMA#1149)

- Status: Accepted (owner, 2026-10-22, #1149: "I accept ADR-0042 Amendment 2 (the owner's direct
  lift in Configure app)")

**Why.** #1116 asks that the owner can see and undo a filter they set. Point 8 and Amendment 1
leave one way to undo a filter: ask PPMA, so a request wakes the Commander, which reads `FILTERS`
and answers a lift. That costs a model call, is slower, and can be refused or misread. And no
screen shows a filter PPMA learned, so a learned filter is invisible unless the owner reads
`GET /_local/filters`.

1. **The owner sees every filter.** The GUI's *Configure app* (formerly *Link your apps*) lists
   the active filters from `GET /_local/filters`, each under the app it belongs to (the app part
   of its `match`: `code:*` under the code app); an app's details list its own. It shows what
   each holds and still reads, in the user's words (`describe` of the match and the exceptions,
   served as `holds` and `except`), the reason, *Set by you* (`set_by: user`) or *Learned by
   PPMA*, when it was set, and how many events it held. Lifted filters show
   collapsed, with when and why. The owner placed it there, beside the app, not on Privacy.
2. **The owner lifts one directly.** *Stop filtering* is `POST /_local/filters/{id}/lift`
   `{reread}` (loopback and owner only, like every `/_local` route). The Core
   (`Filtering.lift`, beside `Filtering.hold`) commits one decision with no model call: the
   Commander's own `lift` op, applied through the Committer, so the record keeps one copy
   (Amendment 1 point 4). The decision's rationale says the owner stopped the filter in
   Configure app and its basis names `owner` `filter:<id>` and the filter, so `explain` reads the
   owner's action; the record carries `lifted_by` (that decision) and `lifted_reason`.
3. **Read again, bounded as before.** `reread` is at most 50 (point 7). The lift names the
   released events and the Runtime queues them as ordinary background events once it commits, the
   same as a Commander lift; recovery owes every released event not yet read.
4. **Invariant 11 holds.** A user's pinned filter is lifted this way too: the owner's direct
   action is their own word, not learning. A learned filter may be lifted the same way; the
   Commander can learn it again only from new noise verdicts (point 3).

Point 8's "lifts one by saying so" stays true; this adds a direct path that skips the Commander.
