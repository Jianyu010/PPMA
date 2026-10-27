---
id: desktop-install-and-controls
title: Install, drive and remove the desktop build button by button
tier: manual
status: probation
differs_by: state
platforms: [windows, macos]
backends: [openai-compat]
estimate_minutes: 120
---

## Goal

Prove that a release candidate a person downloads behaves from the first click to the last: it
installs, starts, saves and tests a model, answers a real request, links one app, survives an
upgrade without losing the candidate's own data, and uninstalls or restarts cleanly. This is the
manual counterpart of `linking-native-app` and the installer checks #1288 asks for; the semester
trace covers a long unscripted run, while this checklist covers the buttons around it.

## Setup

1. Start from a machine with no PPMA installed, and note the candidate tag, SHA and the OS
   version/build under test.
2. Install from the candidate's own release artifact (installer on Windows, `.app`/package on
   macOS), not from a checkout, and note where it installed.
3. Keep a separate empty scratch directory for the data directory, so a leftover personal profile
   is never touched.
4. Have one app fixture ready to link (the synthetic calendar or notes fixture) and a pinned
   `openai-compat` model with its URL, key and id to hand.
5. Have a second machine — or a fresh VM of the same OS — with no PPMA installed, the
   **previous** build (same major version) available as its own artifact, and the same app fixture
   and pinned model credentials as step 4, so the upgrade can link the identical fixture. The
   upgrade step runs on the second machine; the first machine stays candidate-only.

## Steps

1. Install — run the candidate's installer as a normal user. Record any prompt, elevation
   request, signature warning or missing dependency.
2. Startup — launch the app from its installed shortcut or bundle, not the build directory. Note
   the time to a usable window and whether a first-run screen appears.
3. Model Save/Test — open settings, enter the pinned model's URL, key and id, press Save and then
   Test. Record the result text, and check that Save persists after a restart.
4. Essential controls — open the feed, the inbox and the connected-apps list; send one simple
   request and watch the answer arrive in the feed. Toggle any setting the UI offers and confirm
   it survives a restart.
5. Hotkeys — use every hotkey the candidate documents (open app, open inbox, start a request).
   Record any that does nothing or does the wrong thing, and any the documentation names but the
   build does not have.
6. App linking — link the app fixture through the bridge, have it post one synthetic event, and let
   PPMA act on it. Record the linked app, the event and the outcome shown to the tester.
7. Real response — ask one question whose answer needs the linked fixture's data, and confirm the
   answer cites what the fixture provided rather than inventing it.
8. Upgrade, on the second machine — install the previous build from its artifact, launch it, save
   the pinned model, link the app fixture, produce one feed entry, then quit. Install the candidate
   over it, keeping that data directory. Confirm the saved model, linked app and feed history are
   all still there, that a new request still works, and that no second profile was created.
9. Uninstall/restart, back on the first machine — uninstall the way the OS expects. Record what the
   uninstaller removed and what it left behind. **Before reinstalling**, confirm no PPMA process is
   still running and check the OS's own autostart mechanism — Windows startup entries and Task
   Scheduler, or macOS Login Items and `~/Library/LaunchAgents` — for any PPMA entry; a reinstall
   legitimately recreates those, so the check belongs between the two. Then reinstall and confirm a
   fresh start works.

## Pass when

- [ ] The installer completes on a machine with no PPMA, and the app starts from its installed
      location.
- [ ] Model Save persists across a restart and Test reports the pinned model answering.
- [ ] One simple request produces an answer in the feed, and the documented hotkeys work.
- [ ] One linked app fixture posts an event PPMA acts on, and the answer cites the fixture's data.
- [ ] An upgrade keeps the data directory, the saved model, the linked app and the history, and a
      request still works afterwards.
- [ ] Uninstall leaves no running process or stale autostart entry, and a reinstall works.

## Fail when

- The build only works from a checkout or needs an undocumented manual step to start.
- Test reports success without the pinned model answering, or the saved model is lost on restart.
- A documented hotkey or control is missing, or a control does something other than its label.
- The upgrade wipes or forks the data directory, or silently drops the linked app.
- The uninstaller removes user data without asking, or leaves the app half-installed.
- Anything reads from or writes to a real personal account, profile or data directory.

Sign-off: one `signoff.yaml` per platform row next to this checklist's results, naming the
candidate SHA, this case's `case_hash`, the tester, the OS build, the exact agent and model, and
the recorded export (#1291). A sign-off for another SHA or `case_hash` is `STALE` and counts as
missing.
