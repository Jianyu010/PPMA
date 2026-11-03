---
id: eventkit-macos-manual
title: Sense and effect through EventKit on a macOS row
tier: manual
status: probation
# Platform-only feature, honestly outside every automated row: EventKit needs a macOS host
# with Calendar/Reminders access, and every automated lane runs on Linux (owner decision 6,
# docs/plans/2026-10-26-scenario-catalogue.md §5: EventKit keeps an optional Mac checklist;
# D10 makes macOS rows optional, never blocking). The connector-smoke scenario's required
# Linux row therefore covers gcal, gmail, anki, obsidian, feishu, outlook and code only; this
# checklist is where a person proves EventKit against a synthetic PPMA calendar/list.
differs_by: route
platforms: [macos]
backends: [any]
estimate_minutes: 20
---

## Goal

Prove the shipped EventKit connector senses one synthetic calendar change and effects one
approved write through its real EventKit code on a macOS host — the row no Linux lane can
execute, because EventKit has no headless-Linux stand-in.

## Setup

1. Use a macOS machine with PPMA installed from the candidate under test (not a checkout),
   and note the OS build, the candidate SHA and the connector's version.
2. In macOS Calendar, create one synthetic calendar named `PPMA Smoke <date>` and one
   synthetic reminder list named `PPMA Smoke <date>`; keep them empty.
3. Link the EventKit connector from PPMA's *Configure app*, granting only those two
   containers; record what the pairing screen shows.

## Steps

1. Sense — add one event `Smoke sense <date>` to the synthetic calendar, ten minutes in the
   future; run one connector sync (or wait one poll) and confirm PPMA's ledger holds exactly
   one matching `eventkit.*` event naming that event.
2. Effect — ask PPMA for one block titled `Smoke effect <date>`; confirm the command appears
   with its calibrated confidence, the connector writes it into the PPMA smoke calendar, and
   the outcome lands as executed. The synthetic calendar's own write must not come back as
   news on the next sync (echo dedupe).
3. Revocation — in System Settings, remove Calendar access for the connector; run one sync
   and confirm the connector reports the loss honestly (an outage/unavailable report), with
   no effects and no crash.

## Pass when

- [ ] The sense step produces exactly one matching event in PPMA's ledger, with the event's
      own identifier, not a generic echo.
- [ ] The effect step writes exactly one event upstream and the outcome reads executed.
- [ ] The post-write sync reports nothing new (the echo is deduplicated).
- [ ] Revoking access degrades to an honest report, never a silent failure or a retry storm.
- [ ] No real personal calendar or reminder list is read or written at any point.

## Fail when

- The connector reads or writes anything outside the two synthetic containers.
- The effect has no outcome, or the echo is re-reported as new work.
- Revocation goes unnoticed until a user action fails.

Sign-off: one `signoff.yaml` for the macOS row next to this checklist's results, naming the
candidate SHA, this case's `case_hash`, the tester, the OS build, the exact agent and model,
and the recorded export (#1291). A sign-off for another SHA or `case_hash` is `STALE` and
counts as missing.
