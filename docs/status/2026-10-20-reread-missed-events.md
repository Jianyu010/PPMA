- 2026-10-20 — **Read again re-reads every missed app event (#902)**: one click claims all
  eligible refusals durably (no more 25-at-a-time count mismatch) and queues them on the
  background lane in bounded waves, so incoming app events keep flowing; a claimed event is
  `pending`, not missed, until its re-read ends. `GET /_local/events/refusals` now returns
  `{available, pending}` and the home card is replaced by its receipt while a re-read runs,
  returning only for events still refused afterwards.
