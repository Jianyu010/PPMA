- 2026-10-28 — **What is now true (#1838, #1839)**: every profile trace says what opened it. A
  ``trace_start`` now carries ``trigger_kind`` — one name from a closed vocabulary
  (``event``, ``user_message``, ``timer``, ``dispatch_result``, ``surface_change``,
  ``continuation``, ``mission_message``, else ``unknown``) — and a coalesced wake also carries
  ``cause_count``, how many cause ids it carries, so a reader no longer infers the cause from the
  shape of the spans, and ``0`` — a wake that names no cause, so its pass reviews every
  unreviewed change (a recovery wake, or one derived from a trigger that has no ledger id to
  name) — is recorded rather than omitted. It counts the causes a wake *named*, never the ids.
  The two triggers that recorded no ``trigger_token`` now do: a ``ContinuationTrigger`` hashes the
  event whose ingestion it finishes and a
  ``MissionMessageTrigger`` hashes its envelope's ``message_id``, while a
  ``SurfaceChangedTrigger`` keeps recording ``none`` because it coalesces several events and
  cannot claim one of them. The vocabulary lives in ``ppma.common.profiling`` (``TRIGGER_KINDS``)
  because the record layer has to reject a name it does not know — an unknown one is written as
  ``unknown``, never dropped — and the mapping from a ``Trigger`` to a name stays in
  ``ppma.runtime``. Nothing new identifies a user: ``cause_count`` is a count, never the ledger
  ids it counts (``docs/specs/internal-profiling.md`` §3.1).
