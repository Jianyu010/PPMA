- 2026-10-22 — **The user corrects what PPMA knows (#1032)**: each editable statement in *What
  PPMA knows* offers Edit, That's wrong and Forget this. `POST /_local/corrections` has the
  `inbox` app post a `user.correction` with `statement_id` and the new optional `action`
  (`replace | wrong | forget`, contracts Unreleased); the Core applies it itself after the
  model's verbs, and when the model fails (spec §14 rule 18, `core/ingestor/corrections.py`):
  the statement is retired and replaced by the user's own (`origin: user`, which rule 5 keeps
  from every later app event), or by nothing. `about_me` statements are `editable` unless they
  are held work. ADR-0025 Amendment 2 records it, accepted by the owner.
  An app's own record stays (rule 10): the user's statement stands beside it, linked
  `contradicts`, and Forget this is not offered on it.
