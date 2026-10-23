# ADR-0046: One item, several apps: an entry keeps each app's handle

- Status: Accepted (2026-10-23, owner, #1319)

Accepted by the owner: "Accept ADR-0046 as proposed in #1323. Build it."
- Date: 2026-10-23
- Issue: #1319 (follows #1318, spec §14 rule 20)
- Amends: ADR-0025 decision 1 (the entry's shape) and decision 5 (rule 5, read per handle);
  the identity rule of #389; #1092's read-only mark
- Spec: `docs/specs/epistemic-core-v0.md` §4, §6.3, §14

## Context

On 2026-10-23 the user had "play tennis with friends" (22:15–23:15) in their Google calendar,
which the Mac also syncs. Google Calendar (`gcal.event_changed`, seq 64196) and the Mac calendar
connector (`eventkit.event_added`, seq 64197) reported it three seconds apart. EventKit's report
carried the item's `id`, `writable: true` and `calendar_id`. PPMA kept one entry,
`source_app: gcal`, with no handle on it at all. Asked for a meeting at 22:30–23:30, the
Commander saw only Google Calendar's tool, which "can move only blocks PPMA created". So it told
the user to move the event themselves, although `eventkit.move_block` could have moved it.

Part of that loss was a model mistake, fixed by rule 20 (#1318): a dropped verb no longer drops
an app's record. The rest is by design and remains:

1. **An entry holds one source.** ADR-0025 gives an entry one `origin` and one `source_app`.
   Nothing on it can say "EventKit knows this item as `7A0F…` and may change it".
2. **The identity rule merges and forgets.** When a second app's record names the same thing
   (#389: same identity hint, no shared field differs), the observe becomes a `reinforce`.
   `reinforce` keeps only an evidence summary, and evidence never reaches a surface (rule 6). The
   second app's id, its changeability and its container are gone.
3. **Without the merge, the item is duplicated.** Rule 20 lands the second record as its own
   entry, so the Commander sees two entries for one tennis match and must work out by itself
   that they are the same. #1092's read-only mark (`changeable: false` in `claim.data`) is per
   entry, so one entry can say "PPMA cannot change it" while the other app can.

The same happens wherever two apps see one thing: Google Calendar and EventKit, GitHub and
Reminders (a synced issue), Gmail and 163 Mail (one forwarded thread), Canvas and Calendar (a due
date).

Alternatives considered:

- **Keep one entry per app and link them** (a `same_as` link kind). Rule 5 stays trivial, but
  every surface carries the item twice (tokens, #677). The Commander must join the entries on
  every wake. And the link is a model judgment, which a dropped verb loses the same way (#1318).
- **Put the handles in `claim.data`** (a `handles` list). No shape change, but `claim.data` is
  what verbs write: a model's `replace` could drop or invent a handle. And the claim's owner (rule
  5) would own the other apps' handles too.
- **Make the identity redirect move the second app's fields into `claim.data`.** That mixes two
  apps' facts in one claim, which rule 5 forbids. A `writable` from one app would read as the
  other's.

## Decision

1. **An entry carries handles, one per app that reports the item.** A handle holds the `app`,
   the app's `item_id`, its `container` (calendar, list or repository) and its `kind` when the
   report names them, and `changeable` (`true`, `false` or unknown). It also holds the event
   that last reported it and when (`event_id`, `seen_at`) and how it was attached (`by`: `own`,
   `identity`, `model` or `rule-20`). `Entry.handles` is a tuple, empty by default. Like `hold`
   (ADR-0039), it is set only by the Core and never by a verb or a model. An entry with no
   handles is serialized without the key, so stored records keep their shape.
2. **Handles come from typed facts, never from model text.** An app event whose payload names an
   item (`id`, as `ppma.core.changeability.report_of` reads it today) gives a handle for
   `(app, id)`. Its changeability comes from the newest report (#1123), and its container from
   the same payload. The Core attaches the handle to the entry that the event's record landed on
   in this run. That entry is a new one (`own`), the entry the identity redirect chose
   (`identity`), the entry a model's applied verb bound the record to (`model`), or the entry
   rule 20 made (`rule-20`).
3. **One handle, one entry.** An `(app, item_id)` pair is on at most one active entry. A later
   report from that app about that id goes to the entry that holds the handle, by a deterministic
   redirect before the verbs apply, as held work does (#792). If a model binds that report to a
   different entry, the Core moves the handle only when the model's verb applied, and names the
   move on the rationale. A removal report (`*_removed`, or `gone` in the payload) drops that
   app's handle. The entry itself retires only as rule 10 allows (its own app, or the Core after
   `until`).
4. **The identity redirect attaches, it does not forget.** When #389 redirects a second app's
   observe to `reinforce`, the second app's handle joins the entry. So does rule 20: before it
   observes a dropped record as its own entry, it looks for an entry of the same identity held
   by another app and attaches the handle there. Records whose shared fields differ still make
   their own entry (a moved event is a new claim, Amendment 1 point 5 of ADR-0025).
5. **Rule 5 is read per handle.** The entry's claim, `origin` and `source_app` stay the first
   reporting app's, as today. Another app with a handle may add evidence and change only its own
   handle. A changed claim from it is a new record, which contradicts and prevails as ADR-0025
   Amendment 1 says. Neither the user nor a model removes a handle. The user's words about an item
   are user entries, as now.
6. **The Commander sees every handle, and the guard reads them.** An entry renders its handles
   (`app`, `id`, `container`, `changeable`; not `event_id` or `by`). The prompt rule of #1092
   becomes: to change an item, use the tool of an app whose handle is not `changeable: false`,
   with that handle's id; tell the user to change it themselves only when no handle can. The
   deterministic command guard (`commander/assemble.py`, `is_read_only`) checks the handle of the
   command's target app instead of the entry-wide `claim.data.changeable`.
7. **Old entries read as one handle.** An entry stored without handles reads, when loaded, as one
   handle derived from `source_app`, `claim.data.id` and `claim.data.changeable`. Nothing is
   rewritten at startup. `mark_unchangeable` (#1092) writes the handle instead of the claim's
   text and data from then on; an old entry's sentence stays until its app reports again.
8. **No contract change.** Entries are internal. `about_me` statements are unchanged; adding
   handles to a statement later would be an additive contract change with its own issue.

## Consequences

- One entry per real-world item, with every tool that can act on it in view. In the 2026-10-23
  run the Commander would have seen `eventkit` `writable: true` beside `gcal` and offered to move
  the tennis match.
- New pure code in `core/surface/` (the `Handle` model, the per-handle reading of rule 5, the
  one-handle-one-entry lookup beside `identity.find_held`) and in `core/ingestor/` (attaching
  handles after the verbs, the redirect before them, rule 20's identity lookup). The Commander's
  rendering, prompt rule and guard change. A system test: two apps report one item in one
  burst; one entry carries both handles; the Commander's `move_block` to the writable app passes
  the guard, and one to the read-only app is withheld.
- A wrong identity match now merges two items' handles on one entry instead of only losing
  evidence. `by` and the rationale make it explainable, and the one-handle-one-entry rule keeps
  later reports from piling on. A user-facing way to split a wrong merge is left to a follow-up
  issue.
- Spec §4 (entry shape), §6.3 (identity and rule 20), §14 rules 5, 10 and 20, the Commander's
  prompts doc, `ARCHITECTURE.md` (entries) and ADR-0025's header ("Amended by ADR-0046") change
  with the implementation.
- Rule 20 (#1318) keeps its guarantee and stops making duplicates where an identity match exists.
