- 2026-11-01 — **The activation policy is a saved setting and can name one target (#2227)**:
  `PPMA_DELIVERY_PROMOTION` alone no longer decides what PPMA activates by itself. The owner can
  save `~/.config/ppma/promotion.json` — beside `engines.json`,
  `{"schema_version": 1, "promotion": {"github": "ask", "github://owner/repo": "auto"}}` — so the
  policy survives a different shell, a desktop launch or a service, and one repository can
  activate on its own while the rest of its scheme keeps asking (ADR-0053 §2). A selector is a
  scheme or a whole target; `common/delivery.PromotionRules` folds it exactly like the record's
  target (`github://Owner/Repo` is `github://owner/repo`, a mail path keeps its case and a base
  query its query), lets the target's rule win over its scheme's, and asks when nothing names the
  target. The environment still overrides the file for the same selector, so an operator's act
  for one run is not silently defeated by a saved setting, while a per-target rule still beats it.
  A malformed file, an unknown policy, a selector that is neither a scheme nor a target, another
  schema version and two rules that fold into one each fail before the server serves, naming the
  file; a missing file means nothing is configured and every target asks, exactly as before.
