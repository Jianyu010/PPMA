# ADR-0030: Auth v0: one owner per install, app tokens bound to `source_app`

- Status: Accepted (2026-10-16, owner, #334)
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

3. **App tokens are issued by their own call.** `PUT /v0/apps/{app}/manifest` stays idempotent:
   with the owner token it registers or updates the manifest, and with the app's own token it
   updates it; it never issues a credential. `POST /v0/apps/{app}/token` (owner only) mints the
   app's token and returns it once; calling it again rotates (decision 6). A caller that lost the
   response mints again with `revoke_previous=true`, which invalidates the lost token at once
   (no grace period). PPMA stores only a hash. Credential records (hash, app, validity window,
   revocation) are state like a manifest: the Core commits them through `core.commit` (as it does
   for manifest registration), and the `Authenticator` reads the committed records, so a rotation
   or a revocation survives a restart.

4. **The binding is checked before anything is recorded.** The API keeps the principal the
   `Authenticator` returns and hands it to ingress with the batch (`Doorbell.ingest` and
   `check_inbound` take it as an argument). On `POST /v0/spaces/{space}/messages`, every
   message's `source.app` must equal the token's app; otherwise the whole batch is rejected with
   `403 forbidden` and nothing is recorded (ADR-0011). On `/stream`, `?app=X` must equal the
   token's app.

5. **Cross-app reads are the owner's.** Memory views, `explain` and `dispatches` show what PPMA
   learned from every app, so in strict mode they are **owner-only** until reads are filtered by
   principal and flow policy (#137); an app token gets `403`. `POST /v0/spaces/{space}/converse`
   is owner-only too, since its reply draws on the whole external surface (chat moves to an
   outside agent, ADR-0020). Later, an app may read only what the flow policy clears for it.

6. **Revoke and rotate.** The owner can revoke an app's token at once. A planned rotation returns
   a new token and keeps the old one valid for a short grace period, so a bridge can swap without
   dropping events; a rotation with `revoke_previous=true` (a lost or leaked token) has no grace.

7. **Dev auth stays for development.** `--profile fake` keeps permissive auth by default so app
   repos keep working; `--auth strict` turns the real check on in any profile. The `/_demo` and
   `/_local` routes carry no app auth, so a server that mounts them refuses to bind a
   non-loopback address (the CLI checks the host at start; the routes also reject a non-loopback
   client), whatever `--auth` says.

8. **Contract change is additive.** The token route, the `forbidden` error code and revoke; a
   0.x minor bump with a CHANGELOG entry; `docs/contract.md` §8 says this instead of "an open
   question". Conformance gains a strict-auth mode, chosen by the runner, not detected
   from the backend: it is given the owner token, mints app tokens itself, and requires that a wrong
   `source.app` is rejected with nothing recorded, another app's stream is refused, an app token
   is refused on cross-app reads and converse, and a revoked token gets `401`.

## Consequences

- Invariant 1 becomes enforced, not only conventional: an app can report only as itself.
- The bridge keeps one app token per connector in its vault, next to the third-party tokens; the
  user's consent to connect a connector is the owner registering its manifest and minting its
  token.
- In the PPMA app (#335, `docs/specs/ppma-app.md`), *Link your apps* is that owner step: linking an
  app registers its manifest and mints its token with the owner token, and hands the token to the
  app; *Unlink* revokes it.
- Implementation stays behind the existing `Authenticator` port in `api/`, wired by `bootstrap`.
  The Runtime's ingress takes the principal as an argument (decision 4); the Epistemic Core gains
  only the credential records it commits (decision 3).
- Not in v0: user accounts, several users per install (#166), OAuth for PPMA itself, per-tool
  scopes on app tokens.
