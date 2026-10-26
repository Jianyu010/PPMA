- 2026-10-26 — **Every HTTP status has its own error code; a bad stream cursor is refused
  (#1481, #1482)**: `ErrorResponse.error` is now `conflict` (409), `payload_too_large` (413),
  `unsupported_media_type` (415), `unavailable` (503), `timeout` (504), `method_not_allowed` (405)
  and `bad_request` (400, other 4xx) / `internal_error` (500, other 5xx), on contract routes and
  `/_local` alike, where these used to say `validation_error`. A non-integer `Last-Event-ID` on
  `/v0/spaces/{space}/stream` is 422 `validation_error` naming the header instead of replaying the
  whole stream from 0 (docs/contract.md §8; conformance pins it).
