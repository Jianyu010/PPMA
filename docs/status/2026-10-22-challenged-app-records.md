- 2026-10-22 — **A contradicted app record is marked `challenged` by the claim stated last
  (#1143)**: rule 10 stays (only its app retires an app's record). Of the user's correction and
  apps' records the newer claim (`times.stated`) prevails, and every surface marks the other
  `challenged` (`core/surface/challenges.py`); an app's changed report takes the user's entry back
  (spec §14 rule 19), an unchanged one does not. *Forget this* is offered on app records again, as
  a challenge; `Statement.challenged_by` (additive) lets *What PPMA knows* hide the overridden
  record and say the app itself is unchanged. ADR-0025 Amendment 1 revised and
  accepted by the owner.
