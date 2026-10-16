# ADR-0030: Auth v0: one owner per install, app tokens bound to `source_app`

- Status: Proposed
- Date: 2026-10-16
- Issues: #93 (decision), #332 (implementation), #137 (bridge), #325 (engine settings' owner
  token)
- Related: invariant 1 (apps report facts; PPMA decides), invariant 2 (one ingestion path),
  ADR-0011 (ingress rules before anything is recorded), ADR-0020 (west door)

## Context

`api/auth.py` `DevTokenAuth` accepts any non-empty bearer token and does not bind it to an app.
Any client can post events as any app and read any app's command stream. That was right for app
repos developing against `--profile fake`. It is not right once the bridge (#137) hosts many
connectors, each its own app, or once real personal data flows. #325 already introduces a
per-install owner-only setup token for local engine settings.

Alternatives considered: user accounts with OAuth now (too early: v0 is one space per install, and
#166 is the later multi-user API front); mTLS per app (heavy for phone companions and local
connectors); signed messages per app (stronger, but the bearer token already authenticates the
connection and ingress can check the binding).

## Decision

1. **Two principals in v0.** The **owner** (the user of this install; one space per install) and
   an **app** (one per manifest app id; each bridge connector is an app). Read-only agent
   principals for the west door come with ADR-0020's MCP surface.

2. **One owner secret per install.** It is the same token #325 uses for local settings
   (`~/.config/ppma/setup-token`); `PPMA_OWNER_TOKEN` may override where it comes from. Only the
   owner may register or revoke apps.

3. **App tokens are issued at registration.** `PUT /v0/apps/{app}/manifest` with the owner token
   registers the app and returns its token once, in `ManifestReceipt.app_token` (new, optional).
   Re-registering with the app's own token updates the manifest without issuing a new token.
   PPMA stores only a hash.

4. **The binding is checked before anything is recorded.** On `POST /v0/spaces/{space}/messages`
   every message's `source_app` must equal the token's app; ingress (`check_inbound`) rejects the
   batch with `403 forbidden` otherwise, and nothing is recorded (ADR-0011). On `/stream`,
   `?app=X` must equal the token's app. Snapshot reads (`memory/views`, `explain`, `dispatches`)
   need the owner or a registered app (v0 has one space per install).

5. **Revoke and rotate.** The owner can revoke an app's token. A rotation returns a new token and
   keeps the old one valid for a short grace period, so a bridge can swap without dropping events.

6. **Dev auth stays for development.** `--profile fake` keeps permissive auth by default so app
   repos keep working; `--auth strict` turns the real check on in any profile. The `/_demo` and
   `/_local` routes stay loopback-only.

7. **Contract change is additive.** `ManifestReceipt.app_token`, the `forbidden` error code and
   the revoke/rotate routes; a 0.x minor bump with a CHANGELOG entry; `docs/contract.md` §8 says
   this instead of "an open question". Conformance gains tests that run when the backend reports
   strict auth (wrong `source_app` rejected with nothing recorded; another app's stream refused;
   a revoked token gets `401`).

## Consequences

- Invariant 1 becomes enforced, not only conventional: an app can report only as itself.
- The bridge keeps one app token per connector in its vault, next to the third-party tokens; the
  user's consent to connect a connector is the owner registering its manifest.
- In the PPMA app (#335, `docs/specs/ppma-app.md`), *Link your apps* is that owner step: linking an
  app registers its manifest with the owner token and hands the app its token; *Unlink* revokes it.
- Implementation stays behind the existing `Authenticator` port in `api/`, wired by `bootstrap`;
  nothing above the API changes.
- Not in v0: user accounts, several users per install (#166), OAuth for PPMA itself, per-tool
  scopes on app tokens.
