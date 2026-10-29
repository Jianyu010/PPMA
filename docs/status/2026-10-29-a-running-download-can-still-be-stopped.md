- 2026-10-29 — **A running download can still be stopped from its card (#1767)**: the page folded
  a running install into `busy`, the flag that means "a control is mid-request", and the card's
  cancel button was disabled by it — so the one moment the owner wants to stop a download was the
  one moment the button could not be pressed. Watching and choosing genuinely have to wait for a
  download to finish; cancelling is the opposite and must not. `model.js` keeps the two apart:
  `busy` is still a request in flight, and the new `running` flag follows the install's phase, so
  the chooser and the local switch stay disabled during a download while the cancel button does
  not. `local.js` forwards `running` into the card and both directions are pinned in
  `tests/api/test_gui_preference.py`: with `running` alone the cancel is enabled, and with `busy` it
  is not.
