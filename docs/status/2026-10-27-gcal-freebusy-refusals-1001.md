- 2026-10-27 — **#1001 Calendar availability is read and labelled, and a refused grant writes
  nothing**: the `gcal` connector gains a `gcal://freebusy/{start}/{end}` resource that asks Google
  `freeBusy` for the one selected calendar and returns the busy windows it observed plus the gaps
  between them, explicitly marked `free_is_inferred: true` — free time is never presented as
  something the provider reported. A range must be offset-aware, non-empty and at most
  `FREE_BUSY_DAYS` (62) long; an inverted, empty, naive or longer range is refused before any
  request. An answer naming another calendar, an entry that is not an object, a busy list that is
  not a list, and an entry carrying `errors` are all refused as `ProviderError(502)`: a missing,
  partial or failed answer is "unknown", never "free". A revoked or refused OAuth grant now takes
  the explainable no-write path on every gcal write — `gcal.add_block` and both reads inside
  `gcal.move_block` raise `Refused` with what did not happen ("no block was created", "nothing was
  moved") instead of surfacing a raw `AuthorizationError` or retrying, and a revoked grant reading
  availability raises rather than returning an empty calendar. The offline fake Calendar serves
  `POST /calendar/v3/freeBusy` from the events it holds (cancelled and `transparent` records are
  not busy), with `freebusy_extra`/`freebusy_errors` controls for the refusal cases. Eleven new
  offline conformance tests cover busy/free windows, overlap merging, error and foreign-calendar
  refusal, invalid windows, and the revoked read/add/move paths (52 gcal tests green). This does not
  establish anything against real Google Calendar: real free/busy and a genuine revoked-scope
  round trip still need an authorized test calendar (#1001 stays open).
