---
id: windows-stable-manual
title: Install the current stable release on Windows
tier: manual
status: probation
# A different route from linux-stable: the Windows installer rather than install.sh (#1286 §7).
differs_by: route
platforms: [windows]
backends: [any]
estimate_minutes: 30
---

## Goal

Prove that the installer a Windows user downloads selects the approved stable channel, installs,
and leaves a PPMA that starts and answers — the row no lane can execute, because every automated
lane runs on Linux and `install_entrypoint.py` drives `scripts/install.sh` (#1286 §7, #1288 D10).
The automated `windows-stable` row is retired in place for the same reason (#2208).

## Setup

1. Start from a Windows machine with no PPMA installed, and note the OS build, the candidate tag
   and SHA under test.
2. Download the candidate's own Windows installer artifact (not a checkout), and record its
   published checksum so the one you ran is the one that was published.
3. Keep a separate empty directory for the data directory, so a leftover personal profile is
   never touched.
4. Have an app fixture (synthetic calendar or notes) ready if the build offers linking, and a
   pinned model's URL, key and id to hand.

## Steps

1. Channel — open the installer and record which channel it offers: it must be `stable`, the
   release tag the cadence proved, never a nightly or an unpinned "latest".
2. Install — run it as a normal user and record every prompt, elevation request, signature or
   SmartScreen warning, and any missing dependency.
3. Startup — launch PPMA from its installed shortcut, not the build directory, and note the time
   to a usable window.
4. Use it — save and test the pinned model, then send one simple request and wait for the answer
   in the feed.
5. Restart — quit and relaunch; the saved model, the same data directory and the feed history must
   all still be there, and no second profile may appear.
6. Uninstall — record what the uninstaller removes and what it leaves behind, including any
   startup entry or scheduled task.

## Pass when

- [ ] The installer offers the approved `stable` channel and its artifact matches the published
      checksum.
- [ ] It completes on a machine with no PPMA, and the app starts from its installed location.
- [ ] The pinned model saves, tests and answers one request.
- [ ] A restart keeps the data directory, the saved model and the history.
- [ ] Uninstall leaves no running process or stale autostart entry.

## Fail when

- The installer offers another channel, or a build the cadence did not prove.
- The build only works from a checkout or needs an undocumented manual step to start.
- Test reports success without the pinned model answering, or the saved model is lost on restart.
- The installer or the app reads from or writes to a real personal account, profile or data
  directory.
- Anything on the machine is left half-installed.

Sign-off: one `signoff.yaml` per platform row next to this checklist's results, naming the
candidate SHA, this case's `case_hash`, the tester, the OS build, the exact agent and model, and
the recorded export (#1291). A sign-off for another SHA or `case_hash` is `STALE` and counts as
missing.
