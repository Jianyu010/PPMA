# HyperAgent runtime engine settings (#289)

The PPMA GUI at `/app/` uses these local routes to configure the same stable
`Agent.ask` instance that the Core and Missions call. Settings affect subsequent
calls immediately; an in-flight call retains its original engine and cannot
change the replacement engine's health status.

## Run

`ppma serve` selects configured engines on the normal durable default path.
`--profile fake` still uses the offline fake agent; explicit `--agent openai`
uses the existing `PPMA_LLM_*` environment configuration. The Python `build`
API keeps its existing fake-agent default for callers and tests; pass
`agent="configured"` to use saved settings.

```bash
uv run --with keyring ppma serve --auth strict --host 127.0.0.1
```

The browser configuration page is Settings → Configure your model. The desktop
shell supplies the install owner token. Browser development uses the existing
`/app/#token=...` fragment bootstrap, which immediately removes the fragment
and retains the token only in page memory. Never put a token in a URL query.

`--engine-settings PATH` optionally chooses a non-secret settings JSON file;
its sibling `setup-token` is shared by settings authorization and strict owner
authentication. Default: `~/.config/ppma/engines.json`.

## Engines and credentials

Main supports an OpenAI-compatible base URL/model/key, or a locally authenticated
Claude Code CLI. System-1 is optional, OpenAI-compatible only, and is used for
closed-option questions; absent S1 falls back to main. Unsupported Codex/opencode
kinds return 422. No configured engine is valid and produces an explicit error,
never a fake answer.

Credentials use a native OS keychain through optional `keyring`. Plaintext and
file keyrings are refused. On WSL, `PPMA_WINDOWS_PYTHON` may explicitly name an
installed Windows Python executable containing `keyring`, e.g.
`/mnt/c/ProgramData/miniconda3/python.exe`. This uses Windows Credential Manager;
credentials travel through subprocess pipes, never argv, environment or files.
The Windows helper is bounded to 15 seconds and its stderr is not exposed.

Only non-secret settings are written to JSON atomically with owner-only modes.
API responses return `has_api_key`, never the key. A blank key keeps the existing
credential at the same endpoint; changing the endpoint clears it unless a new
key is supplied. Disconnect removes the credential. Remote HTTP endpoints require
the GUI's explicit insecure-HTTP checkbox; HTTPS is the default requirement.

## Local API

| Method | Path | Purpose |
|---|---|---|
| GET | `/_local/engines` | Main/S1 settings and connection state |
| PUT | `/_local/engines/{slot}` | Save, replace or disconnect an engine |
| POST | `/_local/engines/{slot}/test` | Make a real bounded model probe |

All require the install owner token in `X-PPMA-Setup-Token`, loopback peer/Host
and matching browser Origin. They are outside the versioned North Contract.
Responses are not cached. Status is `not_configured`, `untested`, `works` or
`failing`. A connection probe proves basic access; full structured-output and
business-path verification remain separate.

## Verification

Offline tests exercise configuration → Core import, owner-token alignment,
main/S1 switching, secret persistence/refusal, stale health observations, endpoint
changes and HTTP origin protection. The native credential transport uses a stub
in tests. No PR test calls a live provider or touches a real credential vault.

A separate manual WSL verification used the real PPMA default path and the Health
Suite megaentrance app: synthetic `user.request` → real HyperAgent calls → Core
commit → `ui.notify` over SSE → native app feed and `command.outcome`. This does
not certify vision, third-party mail/calendar effects or every health scenario.


## Health Suite "Why?" under strict auth (integration boundary)

The Health Suite `megaentrance` app has a scoped app token. Its
`GET /api/feed/{item_id}/why` calls the north
`GET /v0/spaces/{space}/decisions/{decision_id}/explain` with that token,
which returns **403** under `--auth strict`. This is intentional:
ADR-0030 decision 5 reserves cross-app explanations to the owner, since
the complete rationale and evidence can contain facts from other apps.
With permissive `--auth dev`, the same call works in tests, but that
does **not** establish production compatibility.

**Do not** weaken `OWNER_ONLY`, expose the per-install owner/setup token to
the suite backend or browser, or turn an app's bearer into an owner bearer.
The owner-facing PPMA GUI already sends its own owner token and retains the
original `/app/` shell. To make Health Suite's `Why?` work in production
without granting cross-app reads, the bridge (#137) must implement an
owner-authorized local inbox/`why` endpoint (as specified in
`docs/specs/ppma-app.md` §3.3), or a reviewed principal-filtered
explanation policy. The bridge must verify item-to-decision ownership,
apply flow-policy filtering and never proxy arbitrary decision IDs using
a privileged token supplied to an untrusted app.

Until that scoped bridge integration is approved and implemented,
Megaentrance's `Why?` is **not yet supported under strict auth**;
a 403 is the correct secure response. See
`tests/api/test_strict_auth.py::test_cross_app_reads_and_converse_are_the_owners`.
The original GUI/Model/Feed/Apps/Import assets must not be removed or
replaced by this engine settings PR; its additive GUI smoke test is
`tests/api/test_engine_wiring.py::test_configured_runtime_preserves_the_original_gui`.
