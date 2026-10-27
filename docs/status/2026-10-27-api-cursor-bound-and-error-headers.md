- 2026-10-27 — **An over-long `Last-Event-ID` is a 422, and error responses keep their headers
  (#1500, #1501)**: `/v0/spaces/{space}/stream` refuses a cursor longer than an int64 as `422
  validation_error` instead of a plain-text 500, and the refusal test is time-bounded so a
  regression fails instead of hanging. The JSON error handler now passes an `HTTPException`'s
  headers through, so a wrong-method 405 carries `Allow` and a 503 keeps `Retry-After`.
