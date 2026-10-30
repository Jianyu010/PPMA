- 2026-10-30 — **The answer-shape checker names what it cannot check, and the local leg is not
  offered those shapes (#2117)**: `_schema.verifiable(schema)` walks `properties`, `items`,
  `prefixItems`, `additionalProperties`, the combinators, `not`, `$defs` and local `$ref`s and
  returns the asserted keywords the checker does not implement (`uniqueItems`, `minProperties`,
  `maxProperties`, `propertyNames`, `dependentRequired`, `contains`, `multipleOf`, and a `format`
  or `pattern` value it cannot read). `pattern` and the five Pydantic formats (`date-time`,
  `date`, `time`, `uuid`, `email`) are now enforced, so the common Pydantic shapes stay
  verifiable; anything else makes the router answer the ask with the API and count the new
  `unverifiable` reason, because a local answer it could not check would leave as a good answer
  and fail the mission at `model_validate` instead of being re-asked once.
