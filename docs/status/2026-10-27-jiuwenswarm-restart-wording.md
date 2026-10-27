- 2026-10-27 — **Restart reports no longer contradict their own reads (#807)**: in
  `jiuwenswarm_live_report`, the verdict and the consequence now come from one reading of the two
  post-restart replies. A failed `GetTask` no longer reads as a refutation or as an answer that
  came back ("does not settle it."/"only partly confirms it."), an empty listing with an unreadable
  lookup no longer says `GetTask` "still answers", and a failed listing no longer denies a state
  `GetTask` really returned. New zero-network tests render every expectation/listing/lookup pairing
  and check the written Markdown.
