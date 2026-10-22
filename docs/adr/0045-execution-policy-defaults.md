# ADR-0045: Execution-policy defaults, how thresholds move, and the interruption budget

- Status: Accepted (owner, 2026-10-22: "Accept ADR-0045 as proposed in #1106.")
- Date: 2026-10-22

## Context

ADR-0006 put the auto-execute-or-ask choice in the app: a policy table per (space, app, tool)
with `threshold`, `always_ask`, `pinned` and `origin`, seeded from the manifest, moved by PPMA's
`policy.set_threshold`, never overriding a pinned entry (invariant 11). It left open what the
numbers are, how they move, and what the user sees (#1031, moved from the retired health suite,
#1028). The owner added a fifth question: who decides *when* PPMA may interrupt.

What the code does today (2026-10-22):

- **The rule** (`ppma_contracts.manifest.should_auto_execute`, called by the bridge's
  `Runtime._route`): `effect: none` always runs; otherwise auto iff
  `confidence >= threshold and not always_ask and not requires_confirmation`.
- **Defaults.** `ToolDecl.default_threshold` defaults to **0.8** for every effect. The connectors
  set their own: `eventkit` and `outlook` create/update 0.5, delete 0.7; `gcal` create 0.5; `code`
  (all `external`) 0.5–0.8; reads 0.0. No tool in the tree sets `requires_confirmation`.
  `Store.seed_policy` is `INSERT OR IGNORE`, so a changed manifest default never reaches an
  existing row, even one still at `origin: default`.
- **Emitted confidence.** The default calibrator prior is 0.5 (`fast`: 0.25). Before
  `min_labels` (10) judged labels in a bucket, a model command's confidence is
  `0.5 + 0.5 · (raw − 0.5)`, so it lies in **[0.25, 0.75]**. A new user's calendar therefore
  auto-creates whenever the model's raw self-rating is ≥ 0.5, auto-deletes at raw ≥ 0.9, and a
  tool left at the contract's 0.8 never auto-executes until calibration has labels.
- **Learning.** Calibration learns only from *judged* outcomes (`path: asked`); `auto` outcomes
  are left out on purpose, so a calibrator never feeds on its own output. Nothing in `src/ppma`
  issues `policy.set_threshold`: thresholds never move. The bridge applies one without routing it
  through the threshold rule (it is not itself "subject to policy", as ADR-0006 said), but
  `Runtime._execute_policy` rejects it on a pinned row (`entry is pinned; PPMA may not change
  it`), so the app already enforces invariant 11 on its side.
- **What the user sees.** Nothing: no app or connector shows or edits its table, nothing emits
  `policy.changed`, and the connectors are headless.
- **Missing confidence.** `_route` reads a missing confidence as 0.0, so the app asks. A valid
  command cannot lack one: the envelope requires `confidence` on every command.
- **Interruptions.** The proactivity dial (#820, `settings/proactivity`) sets which wakes reach
  the model and `asks_in_row`; it is not a clock or a count. Every `ui.notify`, `ui.ask` and brief
  reaches the feed and Notification Center at once (ADR-0038 Amendment 1). There are no quiet
  hours and no daily cap. The S2 story (hold an alert until the usual 07:00 wake) has no
  mechanism since the demo was removed (#113, ADR-0018 is superseded).

Three knobs are easy to confuse, and this ADR keeps them apart: **confidence** is PPMA's estimate
that a command is right (calibration, ADR-0006); **threshold** is the user's tolerance for PPMA
acting unasked on one tool (app-side); **the interruption budget** is when and how often PPMA may
take the user's attention at all (PPMA-side). The dial (#820) is a fourth: how much PPMA starts.

## Decision

Each point was a recommendation; the owner accepted all of them as proposed. Alternatives follow
each.

### 1. Defaults for a new user, per effect

A manifest that sets `default_threshold` keeps it. A tool that does not gets its effect's default:

| effect | threshold | always_ask | new user, before calibration has labels |
|---|---|---|---|
| `none` | — (always runs) | — | runs |
| `create` | 0.6 | no | auto when raw ≥ 0.7, else asks |
| `update`, reversible | 0.7 | no | auto when raw ≥ 0.9, else asks |
| `update` not reversible, `delete` | 0.85 | no | always asks until labels lift confidence |
| `external` | 0.85 | no | always asks until labels lift confidence |
| `send` (#1108) | — | hard floor | always asks; no entry changes it, the user approves each send |

Why: creating is cheap to undo; an irreversible change is not; an `external` effect (a GitHub
draft comment, a claim) acts outside the user's machine and may not be taken back; a `send` (a
mail or message delivered to other people in the user's name) cannot be taken back at all. 0.85
sits above the cold-start ceiling (0.75), so a destructive or external tool asks until PPMA has
earned it on that very tool. `send` is the additive effect #1108 adds (#1033, with ADR-0006
Amendment 1): it is always asked, like `requires_confirmation`, a floor no policy row can lower.
A `send` tool may still have a row in the app's table (every tool is seeded), but the row decides
nothing: `should_auto_execute` does not read it, PPMA never sends `policy.set_threshold` for it,
and PPMA's screen (point 3) shows it as a fixed "Always asks" row with no modes and no pin. A
floor is not learning overriding a pin, so invariant 11 is untouched. The floor rule belongs to
#1108, not to this ADR; this table only records it. `reversible`
is already in the manifest and the MCP bridge already treats an irreversible update as
destructive, so the table follows the same line. The connectors' own lower numbers (0.5/0.7) stay
theirs, but each connector re-checks them against this table in the code follow-up.

Alternatives: one number for everything (today's 0.8: either everything asks at cold start or,
lowered, deletes are as easy as creates); always ask until learned (safe but PPMA is useless for
the first weeks, and calibration needs asked outcomes anyway, so the asks are not wasted, but a
calendar add is not worth a question); per-tool numbers only in each manifest (today: every
connector author invents a scale).

### 2. How thresholds move

Only through `policy.set_threshold`, never on a pinned entry, and **asymmetric: stricter fast,
looser slow.** "Never on a pinned entry" is enforced twice: the learner skips pinned rows, and
the app refuses any `policy.set_threshold` (threshold and `always_ask` alike) on a pinned row, as
the bridge already does; #1102 and #1103 keep a test for each side. The refusal is for PPMA's
`policy.set_threshold` only; the owner's own edits, unpinning included, travel by the separate
owner command of point 3, which the refusal does not apply to.

- **Stricter at once.** Calibration cannot see a wrong `auto` command (it is not a label). So the
  threshold is what learns from them: when the user undoes or corrects a command that ran `auto`
  (a `user.correction`, or an app event saying the user reverted or edited its effect, either
  linked to that command's id), PPMA raises that tool's threshold by 0.1 (capped at 0.95), at once, and tells the
  user in the feed. The penalty is keyed to the auto-executed command's id: one wrong command is
  penalised once, however many of those signals it produces. A later, separate command on the
  same object that the user rejects says nothing about the earlier one and is not counted
  against it: it is an ordinary judged label for its own tool.
- **Looser slowly.** PPMA lowers a threshold by 0.05 only when, for that tool, the last 10 judged
  asks were at least 90 % `executed` as issued, at most once per 7 days, and never below the
  effect's floor (create 0.5, update 0.6, irreversible update, delete and external 0.75). It
  tells the user in the feed ("I'll now add calendar events without asking. Undo · Keep asking").
- **`always_ask` is the user's.** PPMA may set `always_ask: true` (after two *distinct* wrong
  auto commands in a row on one tool) but never clears it. A `send` tool's row decides nothing
  (its floor, #1108): neither learning nor a pin makes it run unasked.
- **The user's default changes reach them.** Every change PPMA applies sets `origin: learned`
  (`apply_learned_threshold` already does). A row still at `origin: default` follows its manifest
  default when the manifest changes (`seed_policy` updates only such rows); a `learned` or `user`
  row does not, so a manifest upgrade never undoes a learned change.

Alternatives: never learn thresholds and let calibration alone raise confidence (simplest, and
calibration already makes good tools auto over time; but nothing would react to a wrong `auto`,
which is exactly the case that hurts); symmetric learning toward a target accept rate (moves as
fast down as up: one lucky week makes deletes automatic); learning without telling the user
(silent loss of control, against the spirit of invariant 11).

### 3. What the user sees and can pin

**PPMA's own app shows every linked app's policy in one place**, because most apps (the
connectors) have no settings screen. Per tool: what it does, its effect, and one of three plain
modes, with the number under "details":

- **Ask me first** (`always_ask`),
- **Ask when unsure** (threshold; shown as "PPMA must be at least N % sure"),
- **Just do it** (threshold 0; still asks for a `requires_confirmation` tool).

Each row says who set it (manifest default, learned by PPMA, or you) and has a **pin**. Any change
the user makes is pinned (`origin: user`). Unpinning hands the whole row back to learning: it
becomes `origin: learned`, unpinned; `always_ask` returns to the tool's default (off for every
effect but `send`, whose row decides nothing anyway), so an *Ask me first* row does not ask
forever; and the threshold becomes `max(current threshold, the effect's floor)`, so a *Just do
it* row does not keep running unasked below the floor. Being `learned`, the row does not jump to
a new manifest default either; it moves only by learning or the user. An app with
its own settings screen may also show and edit its table; either way the app emits
`policy.changed`, so PPMA's view stays true.

Getting the user's edit to the app needs a contract addition: the apps report their table (a
`policy.changed` per row on link, or a `policy` resource), and the owner's edit in PPMA's GUI
reaches the app as an owner command, distinct from `policy.set_threshold`, that carries the
whole row: `origin: user, pinned: true` for an edit, and `origin: learned, pinned: false` with the
clamped values above for an unpin. The app applies it to a pinned row too, since it is the pin's
owner speaking. That command is issued only from an owner action on `/_local`, never from a model
decision, so it is not a way around invariant 11; #1104 tests that a pinned row can be unpinned. Its shape is the follow-up's design work (a contract change: minor bump).

Alternatives: each app shows its own (ADR-0006's picture; impossible for headless connectors);
numbers only (precise, unreadable); no pin, only edit (then learning overwrites the user's edit
the next week).

### 4. Missing confidence

**Ask, whatever the threshold.** A command without confidence cannot pass envelope validation, so
it only reaches `_route` malformed or hand-built; failing safe (ask) is right. Today's code reads
the absence as 0.0, which asks only while the threshold is above 0: on a *Just do it* row
(threshold 0) `0.0 >= 0` would run it. So `_route` must treat a missing confidence as "ask"
before comparing (an effect `none` read still runs), and `docs/contract.md` §6 says so; both are
in #1102. Alternatives: reject the command (also safe,
but the user loses a possibly useful suggestion); use the manifest default as confidence (hides a
bug and could auto-execute).

### 5. The interruption budget

**An owner setting in PPMA, enforced by the Core, not a memory entry and not per app.**

- **Where.** One record per space, `settings/interruptions`: quiet hours (start and end, in the
  user's zone, `core/user_zone.py`) and a daily cap on interruptions. It has two kinds of field,
  as the zone record (`{detected, pinned}`) does:
  - `detected_quiet_hours`: the only field PPMA writes on its own, from a sleep/wake pattern an
    app reports (S2's "usual 07:00 wake"). It applies only while nothing is pinned.
  - `pinned_quiet_hours`, `pinned_cap`: written only by an owner action, like the dial
    (`settings/proactivity`). Detection and learning never write or clear them (invariant 11),
    and a pinned value always wins over a detected one.
- **What it governs.** What reaches the user *with a sound or a window*: Notification Center
  banners and question windows from `ui.notify`, `ui.ask` and briefs. During quiet hours, or once
  the cap is reached, PPMA still decides and the feed still lists the item at once (ADR-0038
  Amendment 1 is kept for the feed), but the banner and window are held until the next allowed
  moment: the end of quiet hours for an item held by them, and for an item held by the cap, the
  next day's first moment outside quiet hours (the cap counts per day in the user's zone and
  resets at local midnight). Held items are then shown in order, only up to what is left of the
  new day's cap; the rest stay held for the next allowed moment, so a busy night never ends in a
  burst above the cap. An item whose deadline passes while held is not shown: a question expires as silence
  (ADR-0011), a notice stays only in the feed. Commands that run `auto` in an app interrupt no
  one and are not counted.
- **Defaults.** Quiet hours detected, else 22:00–07:00; cap 10 per day at Balanced. The cap is
  per proactivity level (Quiet 3, Active 15, Eager 20) unless pinned.
- **No bypass in v0.** An answer to the user's own request is not an interruption (they are
  there). An urgent-event bypass (a health alarm) is left to a later ADR, with the owner.
- **In words.** "Don't bother me before 7" in the request box becomes a proposed change to
  `settings/interruptions` that the owner confirms with one click; it is not stored as a
  `user.correction`.

Why not a pinned `user.correction`: a correction is memory the model *reads*; it can be weighed,
superseded by a newer word, or simply not followed. A budget the user sets must hold every time,
so it is enforced in code, not in a prompt. Why not per app: an app sees only its own
interruptions, so ten apps with a cap of 5 each still wake the user 50 times; PPMA is the one
place that sees them all, and the PPMA app is the one that interrupts (ADR-0038). The operating
system's Focus modes stay the user's outer switch.

## Consequences

- New users get an assistant that adds calendar items on its own and asks before changing,
  deleting or sending; it gets bolder per tool only as the user approves, and stricter at once
  after a mistake. Every change of mode is visible and reversible from one screen.
- The defaults live in `ppma_contracts.manifest` (a default by effect when the manifest gives
  none), so every app on the bridge gets the same table. A changed default: contracts minor bump
  and CHANGELOG entry.
- The Core gains a small learner (`policy.set_threshold` from outcomes and corrections) beside
  calibration; it reads only through `StateReader` and commits through the `Committer`.
- The feed and Notification Center stop being the same stream at night: the feed is complete,
  the banners are budgeted. ADR-0038 Amendment 1's "reaches every place" becomes "reaches the
  feed at once, the other places within the budget".
- Follow-ups (unblocked by acceptance):
  - #1102 — effect-based default table in `ppma_contracts`, `seed_policy` refreshing
    `origin: default` rows, connectors re-checked, contract §6 text (points 1, 2, 4).
  - #1103 — the threshold learner in the Core (point 2).
  - #1104 — PPMA's settings view of every app's policy, with pins, and the contract addition that
    carries it (point 3).
  - #1105 — `settings/interruptions`: quiet hours (detected and pinned), daily cap, held banners
    and windows (point 5).
