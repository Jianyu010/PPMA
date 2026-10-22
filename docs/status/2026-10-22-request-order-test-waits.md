- 2026-10-22 — **The request-before-burst test waits instead of sleeping (#1164)**:
  `test_a_request_goes_before_queued_background_intake` now waits for the second event's
  preparation, the request's ask and the burst jurisdiction itself before asserting, so a loaded
  runner no longer fails it (under CPU load the old test failed 5 of 90 runs, the new one none).
  The ordering it checks (#688, #859) is unchanged.
