- 2026-10-29 — **Weekly endpoint query credentials are screened in receipts and D9 evidence (#1287, #1915 F1/F2)**: The scenario runner extracts decoded and encoded query/userinfo values from a handed provider URL before starting the child, withholds declined reasons quoting those values even after URL normalization, and checks the same values in the attempt's `no_secrets` invariant. Malformed or ambiguous short query values fail closed. Offline tests cover both receipt and evidence paths; this does not upload raw artifacts, publish a trusted `run.json`, authorize a baseline, or change the release gate.
- 2026-10-29 — **The endpoint screen keeps the spelling the endpoint was configured with
  (#1918 F1)**: `quote` only emits canonical uppercase escapes, so screening the decoded
  value plus its `quote`/`quote_plus` forms missed the raw query value a child logs when it
  writes the configured URL verbatim, and missed a decline reason a provider had normalized
  to lowercase escapes. `_endpoint_secret_values` now also carries each configured query
  value — the text after `=` in the raw query, before decoding — the raw userinfo tokens, and
  the configured form with its escapes lowercased, so `no_secrets` matches the credential in
  the spelling the attempt's own endpoint carries as well as the canonical ones. The length
  guard still applies to every candidate, so an ambiguous short value stays a refusal. The raw
  userinfo is split at its first colon only, so a password containing colons — which RFC 7617
  permits because it bars colons from the user-id alone — stays one value instead of being
  refused as short fragments (#1918 F4), and a query segment without `=` is screened as the
  nameless token it is rather than contributing nothing (#1918 F5). The offline tests cover a
  `%2f`/`%2b` endpoint logged verbatim, with lowercase escapes, in canonical form and decoded,
  a percent-encoded userinfo password kept as configured, a colon-bearing password kept whole
  and a nameless query token failing `no_secrets` when a log quotes it. The configured
  userinfo tokens carry the lowered-escape form as well, because `quote` can only
  double-encode a value that already holds escapes (#1918 F6).
