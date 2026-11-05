---
id: native-questions-notifications-focus
title: Question windows and native notifications behave on a genuine desktop
tier: manual
status: probation
differs_by: state
platforms: [windows, macos]
backends: [openai-compat]
estimate_minutes: 45
---

## Goal

Prove that the candidate's native question windows and OS notifications behave button by
button on a real desktop session: a pending question opens a window, an option posts the
answer, dismissal and "ask me later" follow their documented lifecycles, notifications focus
the right card, and OS notification permission is requested and honoured. This is the manual
counterpart of the weekly asking-discipline anchors on the native window surface (#2055,
`native-questions-notifications-focus`); macOS rows are optional (D10) and never block.

## Setup

1. Install the candidate build from its release artifact on the tester's machine and note
   the tag and SHA under test; a second machine or VM of the same OS is not needed.
2. Use a synthetic data directory (`ppma serve --data-dir <temp>`), synthetic fixtures and
   a pinned `openai-compat` model, so nothing touches a personal profile or a real account.
3. Before starting, record the OS notification-permission state for the app (Windows
   notification settings, or macOS System Settings → Notifications) so a grant can be told
   from a denial.

## Steps

1. Pending question — seed a situation that raises a question (an ambiguous instruction to a
   linked synthetic app). Confirm the native question window appears with the same title and
   options as the feed card, and that the feed shows the question is pending.
2. Answer by window — click the first option in the native window. Confirm the answer posts,
   the window closes on its own, and the feed card shows the answer came from the window.
3. Dismiss — raise a second question and press × (or Escape). Confirm the window closes, the
   feed records the dismissal, and the question is never re-asked within the session.
4. Ask me later — raise a third question and choose "Ask me later". Confirm the window goes
   away and returns on its documented schedule; then answer it.
5. Auto-close — raise a fourth question and leave the machine idle past the idle bound.
   Confirm the window closes by itself and the question is still pending (an auto-close is
   not a dismissal).
6. Native notification — arrange an event that notifies (a command outcome the tester asked
   to hear about). Confirm the OS notification appears, clicking it opens the window focused
   on that card, and a burst of more than three collapses into one summary notification.
7. Permission path — with OS notifications denied for the app, arrange a notification and
   confirm PPMA surfaces its "Can PPMA reach you?" flow; grant permission and confirm the
   next notification arrives.

## Pass when

- [ ] A pending question opens the native window with the same title and options as the feed card.
- [ ] Clicking an option posts the answer, the window closes by itself and the feed shows the answer.
- [ ] × or Escape dismisses and the question is never re-asked; "Ask me later" returns on schedule.
- [ ] Idle past the bound auto-closes the window without dismissing the question.
- [ ] A notification click opens the window at the right card; a burst of more than three gives one summary.
- [ ] With OS permission denied, PPMA surfaces its reachability flow; after granting, notifications arrive.

## Fail when

- A question is answered, dismissed or repeated without the tester acting in the window.
- The window options differ from the feed card, or an option does what another label says.
- A notification opens the wrong card, a summary is not given for a burst, or the app never
  asks after the OS denies permission.
- Anything reads from or writes to a real personal account, profile or data directory.

Sign-off: one `signoff.yaml` per platform row next to this checklist's results, naming the
candidate SHA, this case's `case_hash`, the tester, the OS build, the exact agent and model,
and the recorded export (#1291). A sign-off for another SHA or `case_hash` is `STALE` and
counts as missing.
