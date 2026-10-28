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
API responses return `has_api_key`, never the key. The keychain entry stores the
base URL beside the key (`{"base_url": …, "key": …}`), and the key is handed out —
to the saved engine, draft tests, health probes and `has_api_key` — only when the
entry was saved for the URL the request targets (#936); a plain pre-#936 entry is
bound once, on first load, to the URL `engines.json` names for its slot (its
current or remembered API backend), and rewritten bound right away — a best-effort
rewrite, retried on the next load. A plain entry no load can bind, because the slot
names no API URL, is deleted: on load, on a save that supplies no key and on
a Disconnect or Forget, never left in the vault for a later save to bind. A keychain value that
is a JSON object but not the exact bound shape is malformed, not a key: it fails
closed, never handed out or rewritten. A blank key keeps the existing credential at
the same endpoint; changing the endpoint clears it unless a new key is supplied.
A Disconnect keeps the credential while the slot remembers an API backend; Forget removes it
(#1344). Remote HTTP endpoints require the GUI's explicit
insecure-HTTP checkbox; HTTPS is the default requirement.

Each slot remembers every backend's last saved settings (#904), under `remembered` in
`engines.json` (never a credential; never a trust pin) and in `EngineView.remembered` with
`has_api_key`. Saving a CLI backend leaves the slot's API key in the keychain for the base URL it
was saved with, so switching back to API at that URL with a blank key keeps it, and a draft test
there may use it. The GUI refills a backend's fields from its unsaved edits in this session, else
from what the slot remembers. Saving API at another URL without a key, or clearing the key,
deletes the key.

Removing the model (`PUT /_local/engines/{slot}` with `{"kind": null}`, the GUI's **Not configured
(keep saved settings)**) only disconnects it (#1344): the slot keeps every remembered backend, its
pins and its API key, so picking the same backend again with a blank key needs no retyping. Only
`{"kind": null, "forget": true}` (the GUI's **Also forget every saved model and its API key**,
confirmed before it is sent) erases them; `forget` with any other kind is refused. A Disconnect
that keeps an API backend's key never touches the keychain; a Forget on a keychain that cannot be
read fails rather than leave the key behind. A failing engine, such as a gateway answering 502,
used to invite a Disconnect that erased what the owner had typed. A Disconnect also keeps the
slot's dispatch check-in, so a reconnect brings it back checked in (the roster hides a slot with
no engine); a Forget drops it, and so does saving a CLI backend in the slot (#1350). A pre-#936
plain key whose bound-form rewrite the keychain refused counts as bound to the URL the next load
would bind it to, so a same-process reconnect there with a blank key keeps it (#1350).

## Engine trust per slot (#433, ADR-0033)

Each slot's engine sits behind its own `ClearedAgent`: a request carrying a label the engine is
not cleared for is refused before anything is sent. `PUT /_local/engines/{slot}/trust` takes
`{"trust": "local" | "approved-cloud" | "cloud" | null, "cleared": [labels]?}`; the pin is saved
in `engines.json` next to the slot (`trust`, `cleared`) and applies to the next ask without
rebuilding the engine. `trust: null` drops it. A slot with no pin takes the install default: cloud
(general only), or `--agent-trust`/`--agent-clear` when the server was started with them. Local
is never inferred from an address. A pin belongs to the slot's provider, its kind and base URL
(#789): another model of the same provider keeps it; every provider the slot has had keeps its
own pin in `engines.json` (`pins`, keyed by CLI kind or by `openai` and the base URL), so switching
back restores it; a switch to a provider with no pin of
its own keeps the previous pin and marks it `trust_kept_from` (the previous provider: its CLI kind
or API host) until the owner sets the trust again, keeping or changing it. A slot with no pin stays
on the default; forgetting the slot's model forgets every pin (a plain Disconnect keeps them, #1344). `EngineView` reports `trust`,
`cleared`, `trust_source` (`owner` or `default`) and `trust_kept_from`. The connection test carries nothing of the user's, so it passes any trust. A System-1
engine the request may not reach hands it to main, which applies its own check; a refusal sends
nothing, so it never marks an engine as failing.

## Saved connections: named API profiles (#1464)

A slot may keep more than one OpenAI-compatible endpoint as a **named connection**: a name, a base
URL, a model and its own key. Connections belong to the install, not to a slot; either slot can run
any of them. A name is 1–64 characters after trimming, cannot be empty and is unique per install
under NFC + casefold. The URL and the model keep the rules above, including the explicit
insecure-HTTP consent for a remote plain-HTTP endpoint. Only OpenAI-compatible backends are saved,
and the save form pre-fills from a draft only while that draft is itself an OpenAI-compatible one:
a slot the owner has switched to another backend still offers what it has saved, never that
backend's endpoint or model under a name that would run it as an API connection. The same rule
covers the remote-HTTP consent: a draft that says nothing about plain HTTP takes the answer the slot
saved rather than reading the missing field as a refusal, so saving a second time can neither drop a
consent the owner gave nor invent one they withdrew.

Saving is never using. Creating or revising a connection only adds or changes a named copy: the
slot keeps running what it ran, and its `EngineView` does not change. Only
`POST /_local/engines/{slot}/activate-profile` switches a slot: it reads that connection's
credential, builds the engine offline and republishes it through the same serialized write path a
save takes, so the slot runs the connection's URL, model and key and its status starts at
`untested`. The slot's own keychain entry receives a copy of the connection's key bound to that URL
(#936), and that copy is what later probes, draft tests and health checks hand out; the connection
keeps its own. Activation bumps `settings_revision` like a save, so a form filled before the switch
cannot reuse an expected revision or copy a key to a URL it was not read for. It also republishes
the per-purpose routes the way a save does: a slot that was disconnected kept its saved route for
the reconnect while the runtime stopped following it, so the switch — the other way back into a
slot — puts the route in force again rather than leaving the Advanced panel naming a route nothing
follows.

`GET /_local/engine-profiles` returns the connections plus, per slot, the one it runs and whether
that one changed after the slot started it. `EngineView` carries the same three facts
(`profile_id`, `profile_name`, `profile_outdated`), so a settings read alone says what a slot runs.
The slot's own view is also the answer for "nothing saved": a view that names no connection means
the slot runs hand-typed settings, and the registry's per-slot marker — read with the sheet and
after this page's own actions — is not consulted for it, because another window saving the slot's
settings by hand clears that marker on the server while this page still holds the old one. A poll
that sees the slot's connection change re-reads the list, so the marker is corrected too, and a
re-read asked for while one is already in flight is owed rather than dropped.
A selection in the GUI is a draft: it never saves, never activates and never reaches the keychain,
and "current" always comes from the server, never from the selection. The row is redrawn from the
view the page holds at that moment, because the status poll republishes a slot's view without
redrawing the settings sheet: a row left holding the view it was drawn with would send a slot
revision the server has already moved past. A repaint the page starts on its own also leaves the row
alone while the owner is in one of its controls — a dropdown it would close, a caret it would move —
though a focused button does not stop it, or a row would stop following its slot after any click.
Such a repaint is delayed, never dropped: the row stays owed and the next poll that runs with the
owner's focus outside it paints it, so a dropdown left alone for a moment cannot leave the row
stale forever. The same holds for the re-read of the whole list that an outside change triggers: it
paints every row but the one holding the owner's focus, and keeps that one owed, so a list refresh
cannot close a dropdown the way a view repaint cannot. A typed key lives only in the open form — the idempotency key a retried save
reuses is stamped by the count of the owner's key edits, never by the key's characters — and
cancelling the form ends that request, so the same words in a new form are a new save.

Every write carries `expected_revision` — the connection's for an update, a rename or an
activation, plus `expected_slot_revision` for an activation — and a 409 names what moved, so the
page reloads instead of overwriting. An open form sends the revision it was opened on, not the
revision of the entry it is rendered from, so a list reload while it stands (another window's
change) turns its save into a 409 rather than an overwrite of the newer connection. Because that
message tells the owner to reload, the page does it for them: a 409 re-reads the list and repaints
the row, and an open form keeps what was typed and takes the revision that is now current, so the
retry it invites is a retry that can succeed. A form takes every field it does not let the owner
edit from the same reload — the update form has no name field, so its rebase takes the name now
current rather than sending the one it was opened with, which would undo another window's rename.

`DELETE /_local/engine-profiles/{id}` removes one connection and its key. A connection a slot is
running is refused with 409 and the slots that use it: it has to be switched or disconnected first,
never disconnected on the owner's behalf. When the vault refuses the erasure, the deletion answers
202 and the record stays `pending_cleanup` until the key is gone. A rename is a versioned write
too — its form sends the revision it was opened on, exactly as the update form does, so it cannot
carry an older name over another window's rename — but a name is not an endpoint: a slot that was
current for the connection follows the rename, while a marker already behind an update the owner
has not applied stays behind, so a rename can never clear `profile_outdated` on its own.

Credentials live in the same native keychain, one entry per connection, never in `engines.json`, a
log or browser storage. The GUI only learns `present`, `absent` or `unavailable` — never characters,
never a prefix or a suffix. `present` needs a timestamped write or read of that entry;
a reference with no such observation reads `unavailable`, which is also what an unreadable vault or
another machine's install looks like. An update is copy-on-write: the new key is written before the
new revision is published, and a failed key write leaves the old revision runnable. A key is only
copied from a connection whose saved URL matches the URL being written, and the page compares the
form the server stores: both sides are trimmed and lose their trailing slashes, so the same endpoint
typed with one is accepted instead of refused. Copying a slot's current
connection reads the slot's own entry exactly as the slot does, so a plain pre-#936 entry the load
has not rewritten yet is that slot's key for the file's URL and is copied, not refused as saved for
another URL.

A vault write is journaled before it happens, so a crash between the write and the publish leaves a
reference the next start can find: an entry whose reference the published connections no longer name
is erased, and one they name is settled. A reference an entry this build could not read still names
counts as named — the item is kept in the file, so its key is kept too. A journal that cannot be
read is not an empty journal: that start erases nothing it cannot account for, and a save that
cannot record its entry refuses before touching the vault rather than leaving a key no recovery
could find. A journal that parses into a shape this build does not know is refused the same way,
never read as empty and rewritten from that view, and one entry inside an otherwise readable
journal that this build cannot parse is skipped by recovery and carried through every later write
unchanged: it is neither acted on nor dropped.

`engines.json` gains `connection_profiles`, `active_profiles` and `slot_revisions` beside `slots`,
`dispatch`, `remembered`, `pins`, `dispatch_pins` and `dispatch_models`. Every save path writes them
back, so a save from an older page or another section never drops a saved connection. A
`schema_version` this build does not know is kept verbatim: the region is preserved, profile writes
are refused with 503, and ordinary settings saves still work. A malformed entry is skipped and
reported in the list's `problems` rather than deleted, and so is one this build cannot hold — a
repeated id, or an entry past the cap — kept verbatim for the same reason. A slot's marker
naming a preserved entry survives the next save and still reports what the slot runs, so a
connection this build cannot parse is never silently turned into "not saved". Connections are read
before the regions that can fail, so one malformed section elsewhere never reads as "no saved
connections" and never lets the next write publish that emptiness: the failed section is put back
verbatim, so its table survives the save that repairs an unrelated one. A readable object whose
`version` this build does not know names its regions too, and an ordinary save publishes
`connection_profiles`, `active_profiles` and `slot_revisions` back exactly as the file had them — the
same rule `chains` already follows — rather than replacing them with this build's empty ones. A root
that is not a JSON object — invalid JSON, an array, a string — names nothing: it fails before the
connections are read, and every write from then on is refused with 503, a saved-connection write, a
slot, trust, dispatch or purpose save alike, because each of them composes the whole document from
what was read and would publish an empty region over the one it could not see. An absent file is the
opposite case and never refuses: it holds no connection to lose.
Idempotency keys are bounded: the 50 most recent non-secret mutations are remembered, so a retried
create or activation replays its result instead of duplicating it. A record belongs to a key and an
operation together, so a client that reuses one key for a create and then for a switch keeps both
answers instead of the second evicting the first. What a key names includes the
revisions that request asked for: the same key with another expected revision is another request
and answers 409, never a stale replay of the first answer. The write creates the file's directory
when it does not exist yet — a fresh install whose owner token comes from `PPMA_OWNER_TOKEN` writes
no setup-token file first — and publishes atomically at mode 0600.

Known limits, recorded rather than hidden: replays answer with the slot's current `EngineView`
rather than a snapshot taken at the first attempt, and a rollback that cannot restore a credential
logs a warning instead of surfacing a recovery flag in the GUI. A switch copies the connection's
key into the slot's own account before it publishes, so a hard kill inside that window can leave
the slot's previous typed key replaced while the file still names the old URL; the connection's own
key is never touched, and the owner recovers by typing the key again or switching again. A saved
connection's write reads the native vault inside the same critical section that decides whether the
write may happen at all — the expected revision, the slot it copies from and the idempotency
fingerprint must all describe one snapshot — so a vault that is slow to answer delays the settings
and health views until it does. The read is one native call that raises rather than waits once the
backend refuses, so the delay is bounded by the prompt the operating system puts on screen.

## Local API

| Method | Path | Purpose |
|---|---|---|
| GET | `/_local/engines` | Main/S1 settings and connection state |
| GET | `/_local/engines/models?kind=…` | On-demand, no-inference CLI model suggestions (OpenCode) |
| PUT | `/_local/engines/{slot}` | Save, replace or disconnect an engine |
| PUT | `/_local/engines/{slot}/trust` | Pin what the slot's engine may see (#433) |
| POST | `/_local/engines/{slot}/test` | Test the *saved* model and update its health |
| POST | `/_local/engines/{slot}/probe` | Test an *unsaved* `EngineUpdate` without saving or swapping |
| GET | `/_local/engine-profiles` | Saved named API connections, and which one each slot runs (#1464) |
| POST | `/_local/engine-profiles` | Save settings under a name: a new connection, never a switch |
| PUT | `/_local/engine-profiles/{id}` | Save a new revision of one connection |
| PATCH | `/_local/engine-profiles/{id}` | Rename one connection |
| DELETE | `/_local/engine-profiles/{id}` | Delete one and its key; 409 while a slot runs it |
| POST | `/_local/engines/{slot}/activate-profile` | Make a slot run a saved connection |

All require the install owner token in `X-PPMA-Setup-Token`, loopback peer/Host
and matching browser Origin. They are outside the versioned North Contract.
Responses are not cached. Status is `not_configured`, `untested`, `works` or
`failing`. A connection probe proves basic access; full structured-output and
business-path verification remain separate.

**Test before Save (#476):** The form enables Test connection when a draft API has
a URL and model, or a CLI kind has been selected. A new `POST /probe` uses the
current form's URL, model, supplied API key and explicit remote-HTTP consent to
make one **billable** bounded synthetic `OK` request. The response says whether
the draft connected, not whether it is saved. The current runtime agent, status,
trust pins, settings JSON and OS keychain are unchanged: only **Save** persists a
model and makes it active for Core/Missions. If the form leaves the key blank,
the stored key can be used only for the *same saved API base URL*; never carry it
to another URL. Invalid or insecure remote HTTP configurations fail before a
model call. The owner token, loopback + origin checks and no-store response
requirements match the regular settings APIs. Preview mode must never simulate
a successful connection or send a prompt. The probe sends no user content.
The existing `POST /test` still tests the active saved model.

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


## Runtime switching, Codex/opencode and 1-second connection status (#292, #376)

The main slot now supports `openai`, `claude-code`, `codex` and `opencode`
behind the same `RuntimeAgent.ask` port. Changing the GUI selection and pressing
Save persists the choice and replaces the agent used by *subsequent* Core/Mission
requests immediately; in-flight requests finish on their previously selected
adapter. No PPMA restart, synthetic profile or new North Contract route is used.
Codex uses `codex exec --json --ephemeral --sandbox read-only ... -` (a Core ask in
*same session* mode resumes instead: see "Codex sessions" below);
opencode uses `opencode run --format json --agent plan`. Prompts travel via
stdin and run in the existing protected subprocess sandbox; credentials stay
in the respective CLI's own authenticated session. CLI JSONL responses use the
existing shape validation / one re-ask contract. CLI versions vary, and real
login/model access must be tested manually before declaring integration ready.

When the model sheet is visible, the frontend refreshes status every 1000 ms
with no overlapping polls, updating only the status light (not input fields).
It shows **Connected**, **Disconnected**, or **Not configured**. The separate
Disconnect button was removed; turning off System-1 disconnects that optional
slot and keeps its saved settings and key (#1344). While it is off and remembers
settings, **Forget System-1's saved settings** sends `{kind: null, forget: true}`
after the same confirmation (#1350). A Forget is sent once: the next Save sends
no `forget`. `GET /_local/engines/health` performs at-most-1-Hz bounded, non-generating
probes: OpenAI-compatible `GET /models` checks for the configured model;
Codex/Claude Code check CLI login status; opencode lists authenticated
providers. Probe failures do not mutate settings or remove API credentials.
An API gateway without `/models` discovery cannot be verified cheaply and
will read Disconnected until support for an alternate safe check is added;
manual **Test connection** still performs an actual inference. Successful
discovery/login is not a guarantee that a later full inference will succeed.
No automatic 1-Hz paid inference is performed.

### Codex sessions (#1199)

Codex tags each request with a prompt-cache key tied to its session, and the provider looks for
a cached prefix by that key. One `codex exec --ephemeral` per ask is a new session every time, so
nothing past Codex's own ~15k-token preamble was ever cached, whatever PPMA's prompt order (#783)
or surface layout (#677) did: on 2026-10-22 jurisdiction and decide asks were 3% cached on codex
against 85–92% on an OpenAI-compatible URL.

The codex backend therefore has a **session mode**, saved with the backend like its model
(`EngineUpdate.session`, `"same"` by default, or `"fresh"`; any other backend refuses the field,
and a slot remembers it across switching backends, #904). In `same` mode a Core ask
(`cli_agents.py`, `_codex_session.py`):

- **resumes its partition's session** (`codex exec … resume <id> -`). A partition is the space
  (`ppma.common.space.ASK_SPACE`, set by `EpistemicCore.handle` for each trigger), the stable
  working-directory slot (#951), the task, the model, the reasoning effort and the ask's
  sensitivity labels. So an ask never resumes another space's session, nor one that holds
  material labelled differently from its own (ADR-0033). An ask with no known space (one asked
  outside a handled trigger) never uses a session.
- **sends only what changed** since that session last saw each section (instructions, every
  context block, tools). An identical section is named `unchanged`; a section that grew at its
  end, like the surface layout's changes log, is sent as "the previous version without its last
  *k* lines, then these lines"; anything else (`NOW`, the event, a rewritten block) is sent
  whole and replaces the old one. The question and the answer shape are always sent.
- **starts a fresh session** when the new material would be at least half of a fresh prompt (the
  surface rebased: a flush), when the history has grown past the first turn by half, after 64
  asks, after 10 idle minutes (the provider's cache is cold by then), or after a failed turn.
- **never lets codex compact a session.** Codex summarises a conversation in place once it nears
  the model's default context window (272k for `gpt-6-luna`). Jurisdiction and decide prompts
  are ~390k tokens, so every such session was compacted to ~110k before its next turn: that
  turn missed the cache, and a section named `unchanged` then meant a summary of it. A session
  runs with `-c model_context_window=<max>` and `-c model_auto_compact_token_limit=<max>`, where
  `<max>` is the model's `max_context_window` in Codex's own `models_cache.json` (872k for
  `gpt-6-luna`; no model named means `config.toml`'s). If a resumed turn's input still shrinks,
  codex compacted it anyway: the session retires and the ask is answered again in a fresh one.
- **splits a prompt too long for one turn.** Codex refuses a turn over 1,048,576 characters
  (`input_too_large`), and a full-surface decide prompt can be longer (#1261). A fresh session's
  prompt over that is sent as several turns of at most 1,000,000 characters, cut at line ends;
  every part but the last asks for a bare `OK`, and the last carries the question. A resumed
  turn that would itself be over the limit starts a fresh, split session instead. The session is
  kept only when every part reported its input count and none lost history; otherwise the
  answer stands and the session retires. "Lost history" means a turn holding fewer tokens than
  the session so far plus one per 8 characters of its own text, which also catches a compaction
  followed by a large part. Outside a
  session (`fresh` mode, attachments, history) an over-limit prompt fails before any run with a
  `BudgetExhaustedError` that names the limit: the request's fault, never an engine outage.
  Live: a 1.26M-character prompt went as 2 parts and was answered; the next ask resumed with
  386,816 of 387,140 tokens cached.
- **charges each ask its own turn.** Codex reports a resumed session's usage as running totals
  since it started; the session subtracts what earlier turns reported.
- **deletes the session's rollout file** (`$CODEX_HOME/sessions/…/rollout-…-<id>.jsonl`) when the
  session retires, when a turn fails or is cancelled (a first turn's included: the id is noted
  the moment codex names it), when Save replaces the codex agent, and for every open one when
  PPMA exits. Only a plain session id (letters, digits, dashes) is ever resumed or used to find
  a file. A draft **Test connection** never opens a session.

Every Core codex ask, in either mode, runs with `--disable plugins`. PPMA's asks need none of the
owner's plugins, and the skills list they inject differs from run to run: on each resume Codex
rebuilt it at the start of the prompt, so a resumed turn missed the cache entirely. Asks with
attachments or history and mission dispatches (their own workspace, plugins kept) stay
ephemeral, as does every ask in `fresh` mode.

Measured with codex-cli 0.163.0 (`gpt-6-luna`): an identical ~66k-token prompt cached 15,872
tokens on each ephemeral run. Through this adapter, five asks of one task over a ~97k-token
growing surface cached 12% on the first (fresh) ask and 100% on each of the next four.

**CLI evidence precedence (#536):** CLI auth-status checks are only non-generating
readiness hints; they can fail in situations where the actual model invocation
works. Once a saved CLI adapter has completed a real ask or explicit
**Test connection**, that result takes precedence over an inconclusive or
failed auth-status poll. The polling **continues**: a successful auth-status check
can restore readiness after an inference failure, and a missing CLI executable
invalidates a previous success. A stale in-flight poll cannot overwrite a newer
real result. Logout without a reliable executable failure may require another
real ask/test to confirm disconnection; a cheap auth-status hint alone cannot
negate a successful inference. Switching providers resets the evidence.
The connection test accepts non-empty text from the real adapter rather than
requiring an exact `OK`; draft tests do not change saved runtime health. The
one-second UI cadence never performs automatic paid inference.


### Model cost: explicit CLI choice (part of #677)

Settings → Configure your model now shows **CLI model (optional)** for Claude
Code, Codex and opencode, in addition to the existing API model field. The saved
model is restored in the editor and goes through `EngineUpdate.model` into the
CLI's `--model` argument; whitespace-only choices mean "use the CLI default".
Switching provider clears the old provider's model rather than silently passing
an incompatible model name to the new CLI. Saving a model change hot-swaps the
adapter for future requests, following the trust-pin invalidation rule above.

The CLI default can consume an expensive subscription or usage budget. PPMA
displays a warning when the model is blank. The user can enter an exact model
ID manually, or press **Find available models**. The owner-only,
read-only `GET /_local/engines/models?kind=opencode` calls `opencode models`
in the same protected CLI sandbox used by login checks, with a 5-second
timeout, filtered output, and no inference prompt. Suggestions are not proof
of subscription entitlement or pricing. Choosing a suggestion only changes
the draft: **Save** applies it, **Test connection** may spend model tokens.

Claude Code and Codex do not yet expose a stable documented, noninteractive
account-specific listing compatible with this interface; they explicitly
fall back to manual entry rather than inventing an outdated or unauthorised
list. CLI versions without the supported OpenCode command also fall back.
The endpoint is owner-token and loopback/origin protected, returns no CLI
stderr or credentials, does not modify settings or health, and is outside
the North Contract. Discovery is user-triggered instead of recurring or
running during one-second health polls.

This does not implement cheaper prompts, shared Claude sessions, complete
billing accounting, or cross-request cache management. Those require separate,
bounded work that preserves per-request trust and context isolation.

### Token prices the owner types (#1861)

An OpenAI-compatible engine reports tokens and no money, so `cost_usd` is unknown
for its asks and PPMA will not guess (ADR-0028 §5: the HyperAgent never prices an
attempt). The owner, however, knows what they pay. Settings → Configure your model
shows three optional fields for an **API** backend — **Input price**, **Output
price** and **Cache-read price** — each in **USD per million tokens**. They travel
through `EngineUpdate.prices`, are stored per slot under `prices` in `engines.json`,
and are returned as `EngineView.prices`; a slot's remembered backends keep their own
(`RememberedEngine.prices`), so switching back offers the numbers again.

Blank means *not priced*, which is not the same as `0`: an explicit zero is a real
answer ("this endpoint is free"), and the file keeps the two apart — a stored `0`
survives a save and a restart, while a blank field is absent. The fields refuse a
negative or non-finite value, and the GUI refuses to save with a message naming the
box, rather than letting the server reject the whole form.

Cache **writes** carry no price of their own. An OpenAI-compatible provider bills a
write as ordinary input, so the price of a write is the input price; a provider that
charges a write premium is not modelled, and PPMA says so rather than quietly
changing what the owner typed. A save replaces the slot's settings like every other
field, so saving a form with all three boxes blank clears the prices; a Disconnect
keeps them with the remembered backend (#1344), and so does the gateway form, which
shows no price inputs but preserves what an API caller set. Activating a saved
connection at the base URL the slot already prices keeps the slot's prices too —
including while the slot runs another backend, whose remembered API entry still
prices that URL: the saved-connection row has no price boxes to resend them, so
dropping them would lose the numbers silently. A connection at another URL activates
as that connection is — its own remembered prices if it has any, otherwise "not
priced".

Prices are part of the slot's settings, so a save that changes only prices moves
`settings_revision` like any other change and a second window's stale
`expected_revision` is refused. They are not one of the keys that clear the slot's
saved-connection marker: pricing a provider is not switching away from the connection
the slot runs.

A hand-edited `prices` object this build cannot read (a non-numeric string, an
unknown key) reads as "not priced" rather than failing the settings page, the same
way a malformed remembered entry is dropped.

This change stores the prices and offers them back; it does not yet spend them. The
estimate that reads them is the second half of #1861, at the atoms the Core and
Missions build: `cost_usd` keeps reporting only what the engine itself measured, an
estimate is labelled as one, and no estimate ever settles a `MonetaryLedger` entry or
acts as a budget (#157). Until that lands, saving a price changes nothing about what
a call records.

### Token usage warning (#677 phase 2)

The home screen checks the existing owner-only `GET /_local/status?space=me`
once at load and at most every 30 seconds after each response. This is a
read-only, non-generating request: it never calls a provider. When the tally's
**completed live** input + output tokens since the PPMA process started reach
the configured threshold, a warning appears above the home screen with the
count and an **Adjust warning** shortcut to model settings.

The status request has a five-second cancellation deadline. Turning warnings
off immediately removes the banner and aborts any in-flight read; changing the
threshold during a read applies the new level without waiting for the next
periodic poll. Use **Refresh saved settings** in the model sheet to reload
provider configuration without discarding unsaved model edits. A model field never edited in this sheet adopts the new server value on refresh; the refresh action is disabled while a read is outstanding. Deliberately aborted polling requests are not connectivity failures.

The model settings sheet takes any non-negative integer token count; decimals
round to the nearest whole number, and 0 is **Off**. Quick **10k/20k/50k/100k**
buttons fill the field rather than limiting it, so an arbitrary saved value
(e.g. 12345) reloads under the same browser key. This is a browser-local UI
preference; a second browser can have another threshold. Missing/malformed/unreachable inference data never claims
usage is safe or triggers an alert. Warnings are advisory only: **no billing
forecast, hard budget, paid health probe or automatic rate limit** is added.
Counters reset when PPMA restarts and can omit failed/in-flight calls; they
must not be interpreted as a subscription quota or a daily sum. Do not use
cassette replay token counts as real current spend. Per-space durable budgets
and retry-aware accounting remain tracked under #157.

The #682 follow-up also preserves an unsaved CLI/API model edit during a
settings reload; persisted values seed only a field that has not been edited.

### Session and total usage, dismissible warning (#779)

The home screen always shows token and call counts fixed bottom-right: **Session** and **Total**.
Total is the completed live calls since PPMA started (`/_local/status` inference tally). Session
counts from the last *saved* change of the main Backend (kind, model, URL or key): an unsaved edit
or a save of identical settings keeps the session. The baseline is browser-local; a save before
the first read waits for the next read's counts, and when PPMA restarts (its counters start at
zero again) the session counts from the restart, with the dismissed warning reset. A saved new
API key alone also starts a new session. A failed read keeps the last counts, dimmed and marked
not current, until the next read; a call count the tally does not report is left out.

The warning compares the **session** tokens with the threshold. It reads "Usage warning: token
usage passed threshold of N" and sits right of the greeting on windows at least 1400 px wide
(under it on narrower ones), never moving the greeting. Dismissing it stores the multiple of the
threshold reached; it returns only at the next whole multiple (2×, 3×, …). A new session resets
that to zero.

### Saved connection summary with Update (#780)

The provider selector is labelled **Backend** and its API choice is **API**. A
slot that has a saved kind and no unsaved edits is shown read-only: its backend,
base URL, model and key state, with **Update** (not Save) and **Test
connection**. Pressing **Update** reopens the editable fields prefilled with the
saved values; the next successful Save returns the slot to the read-only
summary. An unsaved or never-saved slot stays editable, and a failed Save keeps
the entered values and the editor open.

### Review follow-up: removing Main without a Disconnect button

The Main provider selector includes **Not configured (keep saved settings)**.
Selecting it and pressing the existing Save button sends `{kind: null}`, which
disconnects and keeps the saved settings and credential (#1344); ticking **Also
forget every saved model and its API key** sends `{kind: null, forget: true}`
after a confirmation and deletes them, while retaining the original GUI layout
and **not** reintroducing a Disconnect button. A modified but unsaved
provider/URL/model/key makes Test connection unavailable with a Save-first hint;
it must never test the previous saved adapter while appearing to test the new
visible form. The saved engine's 1 Hz status remains a status of that saved
configuration until Save is completed.

## Native Windows Claude Code / Codex CLI (issue #466)

The Windows startup import bug is tracked by #421. Even after that fix, a
normal native-Windows CLI launch **fails closed by design**: PPMA's protected
agent process sandbox has only Linux (bubblewrap) and macOS (Seatbelt)
backends. A Windows CLI that runs as the logged-in user can read PPMA's local
owner token and data directory. Stripping PPMA secrets out of the subprocess
environment **does not** prevent filesystem reads.

For **trusted local development only**, a native Windows PowerShell session
may explicitly opt into that security risk (no WSL required):

```powershell
# Install Claude Code or Codex natively and log in once:
claude auth login
# or:
codex login

# Run from the PPMA checkout; PowerShell must find uv and the chosen CLI:
.\scripts\serve-windows-cli.ps1 -Provider claude-code -AllowUnsandboxedCli
# or:
.\scripts\serve-windows-cli.ps1 -Provider codex -AllowUnsandboxedCli
```

The launcher verifies the selected executable and its existing CLI login,
refuses to run without the explicit switch, and temporarily sets
`PPMA_AGENT_SANDBOX=off` **only inside the server child process**. It
restores the parent PowerShell environment when PPMA exits. It uses the
normal `ppma serve` default, so the GUI still owns Main engine selection:
open `http://127.0.0.1:8765/app/`, select **Claude Code** or **Codex**,
click **Save**, then **Test connection**. Switching between installed,
logged-in CLI engines requires no restart. The GUI uses the same local
owner authentication as all other PPMA settings routes.

This interim opt-in also removes process isolation from agent-driven
missions; do not use it with untrusted prompts, tools, files or CLI packages,
and do not expose the server off loopback. There is **no production-safe
default Windows sandbox** yet. The issue remains open until Windows native
process isolation is implemented and the child is proven unable to read
PPMA's owner token and data under actual Windows tests. The POSIX
sandbox behavior does not change. Offline tests do not certify Windows
host behavior.

### Windows acceptance on a real machine

1. PowerShell: `Get-Command claude, codex, uv` and `claude auth status`,
   `codex login status` should find authenticated local tools.
2. Run the launcher without `-AllowUnsandboxedCli`: it must fail before
   starting PPMA and explain the security decision.
3. Run it with the switch, select Claude Code as Main, Save, Test connection
   and trigger a real Core user request. Verify a real non-empty reply.
4. Without restarting the PPMA server, change Main to Codex, Save, Test
   connection, then trigger another real Core request and verify a reply.
5. Trigger CLI timeout/cancellation. The Windows subprocess group and
   descendants must be gone; no hanging `node.exe` / `codex.exe` children.
6. Restart without the opt-in. CLI inference must be denied; HTTP/OpenAI-
   compatible API inference remains available without a CLI sandbox.

The PowerShell launcher is a temporary interoperability route, **not a
Windows sandbox implementation**. Its limitations are deliberately visible
rather than bypassed silently.

### Repairing broken Windows CLI installations (#466)

If `claude auth status` resolves to a WinGet Node.js `claude.ps1` that
tries to start a missing `node_modules/@anthropic-ai/claude-code/bin/claude.exe`,
the CLI installation is incomplete or its shim is stale. This is **not a
PPMA authentication error**. Check `Get-Command claude -All` and use
Anthropic's supported native Windows installer:

```powershell
# When an old npm Claude Code install is present, remove that npm package.
npm uninstall -g @anthropic-ai/claude-code
irm https://claude.ai/install.ps1 | iex
# Open a new PowerShell window; check which executable wins on PATH.
Get-Command claude -All
claude --version
claude auth status
```

If a stale `claude.ps1` still shadows the native executable, prepend the
official native installation directory for the current terminal only:

```powershell
$env:PATH = "$HOME\.local\bin;$env:PATH"
```

The Codex CLI can be installed without npm/Node via OpenAI's Windows native
installer:

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://chatgpt.com/codex/install.ps1 | iex"
# Open a new PowerShell window.
codex --version
codex login
codex login status
```

Installers are external vendor software: review them and use only their
official HTTPS URLs. These steps prepare the CLI **before** running PPMA.
No WSL is required, and the local Windows sandbox limitation and explicit
opt-in from the section above remain unchanged.

## Native Windows API-key Save and draft feedback (#482)

An OpenAI-compatible API key is stored in the **native OS credential vault**
through Python `keyring`, never as plaintext in `engines.json`. When starting
PPMA from a Windows development checkout, ensure the runtime process has the
dependency before opening the GUI:

```powershell
uv run --no-sync --with "keyring>=25.0" ppma serve --auth dev --host 127.0.0.1
```

The paired Health Suite fix ([ppma-health-suite PR #198](https://github.com/Jianyu010/ppma-health-suite/pull/198))
provisions `keyring` for its PPMA demo child only. The companion fix must be
merged and verified separately; this PPMA GUI change alone cannot repair
missing package dependencies in another repository. If Windows Credential
Manager is unavailable or refuses writes, Save remains fail-closed, without a
plaintext or file-keyring fallback.

When editing a different model or provider, the status label is **Not saved**
and health polling must not show a stale Claude Code/Codex diagnostic as the
draft API's status. A failed Save leaves the entered URL, model, and key intact.
As of #476, **Test connection works before Save** for complete draft settings,
without replacing the active model or persisting the draft key; Save is still
needed to activate the model. For HTTPS URLs, the insecure-remote-HTTP opt-in
is disabled and sent as `false`; switching back to a remote HTTP URL requires
an explicit fresh opt-in. The backend independently enforces the HTTP policy.

## JiuwenSwarm A2A backend (#807)

The main slot accepts a fifth kind, `jiuwenswarm-a2a`, for a running JiuwenSwarm Gateway's A2A
JSON-RPC entry (upstream default `http://127.0.0.1:19100/a2a`). It is a *delegated agent*, shown
in Settings as **JiuwenSwarm (A2A)**, not a model vendor: every ask is one `SendMessage` carrying
the rendered prompt as text, and only the final `response` artifact is read back. Working-state,
reasoning and tool-trace events are never surfaced, stored or logged. System-1 does not accept the
kind (closed-option asks keep an OpenAI-compatible engine), and the A2A endpoint is not the
JiuwenSwarm web UI or a model `api_base`.

The form takes the endpoint, an optional bearer token, an optional model label and a required
attestation checkbox. Saving without the attestation fails with 422; the attestation says the
gateway runs the pinned release with tools disabled or read-only and reasoning exposure off.
`engines.json` keeps the endpoint, the attested flag and the insecure-HTTP opt-in — never the
token. The token goes to the native OS keychain bound to the endpoint URL, like an API key
(#936): moving the slot to another gateway drops it, and a draft probe uses only a key supplied
in the form.

Plain `http` is admitted only for an all-loopback endpoint, and only after the explicit switch;
a remote gateway must be `https` and resolve to a public address. Save applies that rule to the
literal host without resolving it, so it refuses a slot the transport would always refuse; a name
that only resolves to loopback is saved by its address or over `https`. The transport resolves
once and pins the address, follows no redirects, ignores environment proxies, caps the response
and never puts the token in an error. The read bound follows the request (the pinned gateway
echoes the submitted message in its reply's history) plus a fixed reply allowance, and the reply
allowance itself is measured over the task's artifacts, not the echo. Remote usage is unknown, so
answers report it as unknown, a hard `max_cost_usd` ceiling is refused before egress, and an
unanswered send is reported as ambiguous rather than retried.

**Attachments.** The ask sends one text part: an inline text attachment is rendered into that
part, while a picture, a binary file or a URI the remote would have to fetch is refused before
the prompt is built, rather than answered without it.

**Tool traces.** When the gateway's agent calls a tool, the pinned release appends the event to
the same `response` artifact as plain text — `[tool_call] bash`, `[tool_result:bash] …`, and, for
a call the deployment's permission rules refuse, `[PERMISSION_DENIED] Denied by rule: tools.bash`.
Those parts are working state: the parser drops them before building the answer, and a reply that
carries nothing but traces is refused rather than reported. A dispatch therefore shows the answer
even when the deployment denied a tool call, and never shows what the deployment did with its
tools. The streamed parts are stripped by the gateway, so the assembled last part is recognised
as the answer even when whitespace was lost between the tokens.

**Terminal failures.** A submission the gateway refuses still comes back as a JSON-RPC *success*:
the task is `TASK_STATE_FAILED` and its `status.message` carries the reason (`empty query` for an
empty part), with no artifacts. Only `TASK_STATE_COMPLETED` is read as an answer; every other
terminal or non-terminal state is a permanent failure that is never resubmitted, because a second
`SendMessage` would start a second remote task for the same input. An abandoned send follows the
same rule: one POST, and a wait that ends before the reply is reported as ambiguous ("reconcile
remotely, never auto-resubmit") because the gateway may still be working on it.

**Cancel and restart.** PPMA never sends `CancelTask` and never reconciles with `GetTask`:
canceling a mission stops PPMA's wait only. The pinned release keeps tasks in memory, so a gateway
restart loses them and an answer that never arrived cannot be recovered — that dispatch stays
permanently ambiguous, and the owner resubmits only after checking the gateway themselves. An
acknowledged cancel would say nothing about work the agent had already started, so it must not be
read as one.

**Health and Test connection.** `GET /_local/engines/health` reads the gateway's Agent Card
(same-origin, pinned protocol, token attached) instead of spending an inference call; its detail
names the endpoint as reachable or the refusal reason. **Test connection** still performs one
bounded synthetic ask, so it can spend the gateway's own model budget.

**Dispatch roster.** With the slot checked in, `jiuwenswarm-a2a@main` is a text-only candidate
after every workspace CLI and before other URL engines: the roster runs it through the slot's own
`JiuwenSwarmA2AHarness`, records `jiuwenswarm-a2a@main` as the engine and describes the mission as
research-and-draft only. A dispatch with a tool scope, a stop condition or a hard token/cost
budget never routes there — each is a refusal at send time, so the roster drops the candidate
before `choose` rather than failing a mission another engine could answer. The gateway is never
given a workspace.


