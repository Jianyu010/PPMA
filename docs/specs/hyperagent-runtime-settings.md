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
| GET | `/_local/routing` | The local-first switch, the local engine and API readiness (#773) |
| PUT | `/_local/routing` | Save the switch and its deadline bounds (#773) |
| GET | `/_local/routing/diagnostics` | How many asks switched, to what, and why; counts only (#773) |
| PUT | `/_local/routing/local` | Connect a local service the owner already runs (#773) |
| DELETE | `/_local/routing/local` | Forget the local engine, switch routing off, and stop a runtime PPMA started (#773) |
| POST | `/_local/routing/local/start` | Start again the runtime PPMA owns; never one the owner runs (#773 §8.1) |
| POST | `/_local/routing/local/probe` | Non-generating check that the local engine lists its model |
| GET | `/_local/routing/local/candidates` | What this machine could install; read-only (#773) |
| PUT | `/_local/routing/local/selection` | Record the candidate the owner chose; installs nothing (#773) |
| POST | `/_local/routing/local/install` | Open an install for a pinned candidate and start it (202, #773) |
| GET | `/_local/routing/local/install` | Every install attempt this PPMA remembers, newest first (#773) |
| GET | `/_local/routing/local/install/{job_id}` | One job's record: phase, bytes, what the checks measured, why it ended (#773) |
| POST | `/_local/routing/local/install/{job_id}/cancel` | Stop an install; what landed stays (#773) |
| POST | `/_local/routing/local/install/{job_id}/resume` | Continue a paused install (#773) |
| POST | `/_local/routing/local/install/{job_id}/attach` | Make a finished install the local engine and switch routing on, in one save (#773 §8.5) |
| DELETE | `/_local/routing/local/model` | Delete the model PPMA downloaded and prove it was PPMA's; leaves API settings and foreign models alone (#773 §8.2) |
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

## Local model preference and fallback routing (#773)

A local model is optional. With none attached, PPMA answers exactly as before; attaching one
never becomes a precondition for using PPMA.

Current design: [ADR-0052](../adr/0052-optional-local-model-task-routing.md). This section's
original rollout constraints are superseded where the following rules say so: admitted tasks are
`converse.reply`, `ingest.gate`, and `ingest.extract`; exit checks, intake, jurisdiction,
Commander decisions and mission execution keep their existing chain. Exit checks remain excluded
following a synthetic false-retirement counterexample; schema validity is not factual quality.

**One switch, and it never grants data clearance.** `local-first-switch-v4` (ADR-0052
Amendment 3) replaced the participation dial: `enabled` is one boolean, named 本地优先 / *Local
first*. On tries an eligible local model first with one API backup, on any explicit local failure
(unavailable, timeout, transport error, invalid response) and only then. Off is API-only,
forbidding local foreground, fallback, shadow, scoring samples and generative warm-up even on API
failure; an off-state API failure returns the API's own error. Nothing between the two states
exists, so no request carries a strictness, a percentage or a middle tier, and `RoutingUpdate`
refuses both `strictness` and `shadow` (`extra="forbid"`). Every physical send retains per-engine
clearance (ADR-0033), and at most one target switch is allowed. API-only with no main peer returns
unavailable. Switching off cancels a pending comparison and revokes a local send waiting for its
slot. The request's switch budget and absolute deadline otherwise stay frozen.

**A saved file from an older PPMA is mapped, not reinterpreted.** A file carrying today's policy
version keeps its saved switch. Without one, routing disabled or the old API-only right end becomes
off, while the local-first left end and every old middle position become on; a file with no saved
position is off. Old scoring and parallel-comparison enables are forced off on every read whatever
the version, and a save writes that block off. The answer carries `migration_required` and
`legacy_policy_version` until an explicit save rewrites the file in today's shape
(`tests/hyper_agent/test_engine_routing_settings.py`, `tests/api/test_gui_routing_payload.py`).

**Two peers, two bindings.** While the feature is on, the API target is the main engine's own
binding: the router does not reach it through the runtime agent's closed-option dispatch, which
would send an Options shape to System-1 and even let a failed System-1 be answered by main inside
one target (§20 R11). Measured through that hop, the engine credited with answering would not be
the engine that did, and a shadow pair would compare the wrong two models (H10). So with routing
on, an Options ask takes the same two peers as any other ask, and System-1's fast path stays a
feature-off path: switching the local model on does not quietly move closed-option questions to a
third engine. With no main engine configured there is no API peer, so the local model is the only
target rather than the second half of a pair that cannot exist.

**Two legs, two recordings.** Record and replay keep both legs of an ask in one cassette, so each
leg names itself in its key: the local leg by provider, model, endpoint and policy version, the API
leg by the main slot's adapter, model, endpoint and policy version (§20 A01). While the feature is
on, an engine change on either side starts a new namespace — a take recorded from an `openai` main
is not replayed as a `claude-code` main's answer, and one local model's answer is not another's. The
switch is deliberately in neither key: the preference decides which leg is asked first, not what an
engine answers, so flipping it must not invalidate a recording.

**The router is above the tape, so replay runs it again.** The cassette sits inside each leg, not
around the router, and the tally only reports it: a replayed ask reads the switch as it stands now,
asks the leg that switch prefers, and looks for *that* leg's record. A take recorded with the
switch on and replayed with it off therefore asks the API leg and raises `ReplayMiss` instead of
serving the local answer, unless the same take also recorded the API leg for that request;
replaying with it on from the same file still answers `replay:local`. That is the shape the handoff
asks for (§17: record/replay per engine leg, with the preference and the technical route re-enacted
in HyperAgent, not replayed), and it is pinned at the composition root, not only on hand-built legs
(`tests/bootstrap/test_local_leg_replay.py`). The consequence is honest but sharp: a take is only
complete for the state it was recorded under, and a route no engine ever answered in that state
cannot be replayed at all.

**The engine namespace is the router's, not the cassette's.** With routing off the chain keeps the
plain request key the legacy System-1 path has always used, because §17.1 requires feature-off to
keep an existing cassette's identity. So the two per-leg namespaces above exist only while the
router runs: an install with the feature off that re-points its main slot still finds the previous
engine's record under the plain key and serves it as `replay:<adapter>`. That residue is the price
of not rewriting the identity of every agent on the system; it is named in the handoff's finding A01
rather than hidden, and an install that wants the stricter identity has routing on.

**There is no middle: the two states are the whole policy.** The graded positions, the evidence
profiles that used to admit them and the cost formula that ranked them were removed with the dial
(`hyper_agent/adapters/agents/dial.py`, deleted; ADR-0052 Amendment 3). §10.3's `lambda(s)` and its
`J_local`/`J_api` comparison priced a middle position that no longer exists, and the local model is
now never admitted or refused on a quality score: a supported request goes local-first when the
switch is on, and a missing history of scores is not a reason to prefer the API (§8.3.1). What
remains of §10.3 is its step-2 filters below, which are about the candidate rather than a
preference.

**A candidate that cannot meet the deadline is dropped before the switch is read.** §10.3 step 2
removes what capability, the full window, clearance, health or the deadline rules out, and only then
do steps 3 and 4 pick a first target. Four of those filters are visible in the router: a request
bigger than the window the local engine reads is never sent there to be cut (§20 R13, `too-large`),
an ask carrying a file whose class the model's reviewed entry does not include goes to the API with
the file intact (§20 R13, `no-media`), an ask carrying more inline text than one message shows goes
to the API rather than to an engine that would be asked about a note in the file's place (§20 R13,
`text-dropped`), and a local leg whose own measured answers outrun the local wait is never started
(§20 B12, `too-slow`). The last one is what stops an interactive reply from spending one attempt to
rediscover what the previous sends already showed: a leg whose answers do not fit the local wait
cannot answer inside it, so the API answers at once instead of the owner waiting out a bound that
cannot be met. All four filters are about the candidate rather than the switch, so they hold in both
states, and each is recorded with its reason so the counts distinguish "the switch changed" from
"the preference could not be honoured". The measurement is the foreground
send itself (`latency.py`), which means a cold start is inside the first span rather than excluded
as a warm-up; the window is bounded and every percentile is a nearest-rank one, so each number
reported is a duration some send actually took. Below a small minimum of observations the filter
claims nothing, so a fresh install - or one slow answer during a model swap - cannot take the local
model away from the owner who just attached it. The window is one engine's: it carries the identity
its samples were measured on - the model, the pinned digest when this build chose the bytes, and the
serving runtime's build - and starts empty when any of those changes, so the p95 a slow model earned
cannot go on filtering the model that replaced it, and neither can the p95 an older runtime earned
(§20 E04, which lists runtime beside model and quantization; the rule §18.3 applies to pairs,
applied here to the one window that had no identity to check against). Memory pressure is not
covered: this build reads no RAM or swap figure, so nothing here claims to notice it, and the local
leg's own p95 is the only latency signal that exists.

**A file the local model does not read keeps its file and changes engine.** The capability half of
§10.3 step 2 is the media class: `media_classes` names every class a request's attachments belong to
(`text`, `image`, `pdf`), and a reviewed catalog entry declares which of those its model reads (the
three shipped models declare text only). When the request carries an image or a PDF the declared set
does not include, the local target is dropped and the API answers with the attachments whole - not
dropped, not a question reworded to fit, because either would answer a smaller question while still
looking like an answer. A mixed ask is judged by every class it carries: a picture beside a PDF
still needs a model that reads both, which is why the filter reads the set rather than the single
class the route key uses. The declaration travels the same road as the window: catalog entry to
install request to install record to the view routing reads, so the rule reads this model's own
claim rather than whatever the catalog says today. An unknown set is not a refusal. An attach, a
model the owner already held and a record for a different model all answer "not known", and a vision
model brought by the owner keeps being asked with pictures; only a declared set can filter anything.
The shadow sampler applied the same rule while it ran, counting `no-media` beside `too-large`,
because a pair would otherwise have compared an answer to the text alone (§8.3.4 stopped it).

**A text file past one message's budget is not read either.** `TEXT_BUDGET` bounds what one chat
message shows, and the adapter that applies it puts a note where the file was, so the ask that
reaches an engine is a question about a note. That ask is cheap — 45 tokens where the file was
65 540 — which is why the window check cannot refuse it and why it needs a reason of its own: past
that budget the local target is dropped (`text-dropped`) and the API answers, with the
attachment carried whole. The claim is exactly that the local engine is never asked a question it
cannot see, and not that the API reads the file: an API leg sharing the adapter shows the same note,
so raising the budget is a separate decision (§20 R13). The shadow sampler counted it apart from
`too-large` too, because a pair would have compared two answers to a question neither engine was
shown the file for.

**Only an availability failure pays for a second target.** A timeout, a transport error and a
clearance refusal are worth the one switch, because the other engine could genuinely answer. A
budget refusal is not: money, tokens and the ask's own time are the owner's policy, so
`BudgetExhaustedError` ends the ask with its reason instead of spending a second budget (§20 R09).

**One wait per leg, and no artificial total.** `interactive_deadline_seconds` (default and maximum
120 s) is how long the *local* leg of an interactive reply may take;
`local_background_deadline_seconds` (default `None` → 300 s) is the same figure for a background ask
that nobody bounded. The API leg is not measured against either: it runs on the caller's own deadline when the caller passed one, and
otherwise on its own engine allowance, so what the local phase spent never decides how long the API
may take (handoff §8.3.3).

The runtime therefore stamps no reply deadline of its own. `Runtime._stream_converse` used to compute
one absolute instant when it accepted a turn (`INTERACTIVE_REPLY_SECONDS = 120`), carry it on
`UserMessageTrigger.deadline` and let every ask of that reply inherit it; the local-first router then
had to split that one bound between the legs, which is where the fixed 90 s / 25 s arithmetic came
from — and a fixed 25 s on the API fallback is exactly what the handoff forbids. A turn's ask now
carries `deadline=None` unless the caller set one (a dispatch passes its run's deadline, and that
real instant is still honoured for both legs). The router computes `local_wait(request, settings)` —
the owner's figure for the task's kind, clamped by the caller's `budget.max_seconds` and deadline —
and gives the local attempt `attempt_window(local_wait)` = that figure less five seconds of
finalization reserve. A remainder too small to hold a usable slice starts no target at all and the
caller gets an explicit failure instead of a late answer.

Every reply a user waits for takes that one path: the contract's converse route and the inbox
request box's answer both call `Runtime.converse`, so no endpoint can answer a waiting user without
the waits the router gives each leg, and a new one would have to bypass converse to do it (#773).

**The local engine is a separate binding, never a third slot.** It has its own provider, loopback
endpoint, model and trust, and it joins no dispatch roster and no mission. `PUT
/_local/routing/local` accepts only a loopback IP literal (`127.0.0.1` or `[::1]`), refuses
`localhost`, and is the path for a service the owner installed and started themselves — nothing
is downloaded there. Its transport never uses `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` and refuses
redirects, so a prompt bound for `127.0.0.1` cannot be handed to a proxy. The probe is
`GET <base>/models` over the same transport: it proves reachability and the model's presence
without a prompt, so it spends no tokens.

**A binding records the endpoint the owner gave; the client speaks the path that endpoint mounts.**
Ollama's natural spelling is its daemon root — `http://127.0.0.1:11434` is what its own docs, the
attach flow after a managed install, and its `/api/*` API all use — but that root serves neither
`/models` nor `/chat/completions` (measured against a real daemon: both answer 404). Its
OpenAI-shaped API sits one segment down, at `/v1`. So a base URL with an empty path is read as
"this runtime's root" and `/v1` is appended for both the probe and the routed leg; a URL that
already names a path (`/v1`, a gateway's own base, a proxy prefix) is used as given, so a working
spelling is never rewritten. One rule, two callers, and the stored binding keeps what the owner
typed — the card shows the address PPMA was pointed at, not a spelling it rebuilt.

The probe therefore reports four states, each naming the address it asked, because an owner
fixing a local engine needs to know which of them happened: nothing answered there; something
answered and refused the request (`answered HTTP 404, not a model list` — another service on the
port, D11); something answered with a body that is no model list (`not a local model runtime`);
or the runtime answered and does not list the configured model. Naming the endpoint is the point
when a second service owns the port: the owner has to know which address was checked before
deciding what, if anything, to stop — and PPMA stops nothing that is not its own (§8.5).

`engines.json` stores both under `routing` and `local`, in one atomic `0600` write with the slots.
The local section holds no credential. A saved `policy_version` other than this build's is shown
as `migration_required` and mapped to one of the two states (the older dial's ends meant something
else, so it is translated rather than copied — §8.3.2's table); saving under this build rewrites
it. A malformed `routing` or `local` section is dropped with a warning and switching stays off —
it never fails the engine slots.

**Choosing what to install is read-only.** `GET /_local/routing/local/candidates` returns a
`HardwareSnapshot` (platform, machine, CPU count, total memory, free disk, reported accelerator)
and at most three reviewed candidates. It installs nothing, starts nothing and sends no private
context anywhere, so opening the card is always free. A candidate is offered only when its
published memory guidance fits inside 80% of physical memory and its download fits in free disk;
a machine that will not report its memory is offered nothing rather than a guess. Ordering is by
what a trial would cost, smallest first, because this build has no latency or quality measurements
on the owner's hardware: every candidate reports `unprofiled`, and an empty list is a normal
`api_only` answer with one bounded sentence, not an error or a prompt to install. A candidate
carries a manifest digest, and this build pins all three: each digest is the sha256 of that tag's
registry manifest body, which is what a daemon reports as the model's own digest in `GET /api/tags`,
and `download_bytes` is that manifest's layers plus its config blob — the total a pull reports. The
recipe is checked rather than assumed: hashing a tag's fetched body reproduces the digest the store
reports for that model, on every model this machine held — including `llama3.2:3b`, pulled here for
the purpose, which then reported exactly the pinned digest and exactly the pinned total — and each
computed total equals the reported size byte for byte, which is why the other two entries' round
"about 2 GB" figures gave way to their observed totals: that number decides whether a download is
offered at all and how a shortfall is worded. `digest` stays nullable, and an install refuses an
unresolved one rather than pull a tag that can be re-pointed: a pinned digest keeps its meaning when
the tag moves upstream, which is the whole reason to pin one. No candidate in this build is in that
state.

**Choosing is not installing.** `PUT /_local/routing/local/selection` records the candidate the
owner picked, the variant tag it maps to, its digest and the window to start from, and nothing
else: the local engine is not bound, routing is not enabled and nothing is downloaded. The request
names the `snapshot_id` the choice was made against. That id names the *machine* — platform,
machine, CPU count, physical memory, accelerator — and deliberately not its free disk: disk moves
by itself while the card is open, and an id that folded it in refused every confirmation on a real
box with "the machine changed". A machine of another shape is still refused and its chooser shown
again; free disk is re-read at the choice and compared with the download it would spend, and a
shortfall gets its own sentence with both numbers ("`qwen3:8b` no longer fits: the download needs
4.9 GB and 1.0 GB is free"), because that owner can act and one reading "not a candidate" cannot. A
candidate id this machine was not offered is refused because it was never reviewed for it. The
saved window starts conservatively at 8k, because the advertised window is not the usable one, and
the choice persists with the other local settings.

**Confirming opens a job, and the job is the answer.** `POST /_local/routing/local/install` takes
only the choice — `catalog_id`, the `snapshot_id` it was made against and an `idempotency_key` —
and answers `202` with the record. It names no tag, digest, size or volume: those come from this
build's catalog and this PPMA's own data directory, so a request cannot open a download that was
never reviewed and a browser cannot choose where several gigabytes land. The machine is re-read and
the catalog re-filtered exactly as when the owner chose, so a stale reading or a candidate that no
longer fits is refused (`422`) instead of downloading; a candidate with no pinned digest is refused
with the reason rather than resolved at install time. The walk starts immediately on the event loop
and is never awaited by the request, because a download outlives it. One job runs at a time, so a
second confirmation while one is in flight is refused instead of spending the owner's disk and
bandwidth twice, and repeating the same idempotency key answers the same job rather than opening a
second. `GET …/install/{job_id}` reads the record, `…/cancel` stops it (a stop is the owner's
decision, not a failure, and what already landed stays), and `…/resume` continues a paused one. A
cancelled or failed attempt stays in the list: the record is the explanation of what happened. An
install on its own does not attach the engine — the local binding still names the endpoint the owner
chose — so a finished download is a prepared model, not a routed one, and the card says exactly that
until the last step is taken.

**The last step binds and enables in one save, and re-checks the record first.** `POST
…/install/{job_id}/attach` is the doc's final wizard action («install and enable»): it makes the
verified model the local engine *and* switches routing on, in one write, so there is no state where
routing points at a model that was never bound. It re-checks three things rather than trusting the
record, because a record is a past observation: the job is `ready_unprofiled`, the runtime still
holds that tag **at the digest the choice pinned** (a tag can be pulled again to another manifest, and
the reviewed bytes are the point), and no *other* local endpoint is already attached — silently
repointing an engine the owner connected is a change they did not ask for, so it is refused with the
endpoint named and they can disconnect it first. The deployment mode recorded is `external` on
purpose: this build pulls a model into a runtime the owner runs and never launches one, so `managed`
would claim a process PPMA does not own. The model is PPMA's; the service is theirs. A refusal writes
nothing, so a 422 leaves the previous state exactly as it was. Because the same flow has just timed
this model answering, the attached engine starts at `works` with that measurement ("answered the
install's test question in 2.0 s") rather than at `untested` directly under a line reporting the
same seconds; a later process holds no measurement of its own and says `untested` again, which is
what it then knows.

**The window is handed over, not assumed.** When PPMA starts a runtime it passes the window as
`OLLAMA_CONTEXT_LENGTH`, taken from the saved choice *for that same candidate* — the conservative
8k, or whatever the owner widened it to after a trial — and any value inherited from the owner's
shell is cleared rather than allowed to decide what PPMA's own daemon reads. A window left to the
daemon's own default is smaller than the catalog advertises, a prompt past it is cut with no error
at all, and the truncated answer comes back looking like an answer. The install record keeps the
window it asked for, and a restart re-asks for that same number, so the process that was
benchmarked and the process later routed to cannot differ; a record written before the window was
kept says `None` and starts the runtime without one, because a missing fact is not a zero. A window
handed over is a request rather than a fact, though: the number reaches the launch that was started
with it, and what answers that endpoint later is whichever daemon holds it. So the install also
reads back what the engine is actually serving, once the model is loaded (§8 line 224), and keeps
that beside the request.

**An ask past that window is not trimmed to fit.** The number is handed out *and* read back:
`LocalEngineView.context_tokens` names the window the running engine reads, as far as this build has
established it — the smaller of the window PPMA asked a launcher for and the window the daemon
reported it had loaded, because asking is not enforcing and the engine that answers is the one an
ask has to fit. A measurement is also the only answer for a runtime the owner already ran, which
PPMA never sized at all: started without `OLLAMA_CONTEXT_LENGTH` it reads 4K while the catalog
advertises 40K, and every long ask sent there comes back cut (§12). It never widens past the
request, since the memory fit the install was accepted on was computed at that number, and it is
one observation of one load — a daemon restarted smaller afterwards keeps the older figure until
the next install corrects it. A record for another model, or one that holds neither number, says
`None`. Against a known window the
router compares the ask's own size before sending: four ASCII characters to a token and one token per
non-ASCII character, because a Chinese character costs about a token and the Core's `chars / 4` would
under-count exactly the asks that matter here. An ask over the window is not sent to the local engine
at all: the API answers and the refusal is counted as `too-large`, a switch reason beside
timeouts and clearances. Nothing is trimmed to make it fit and no label is dropped, since either
would answer a different question while still looking like an answer. A shadow pair met the same
rule (a pair whose local half was cut would have graded one question against another), an unknown window
blocks nothing (a guess is not a limit), and the estimate is a floor rather than a ceiling: it counts
the text — instructions, question, context, history, a shape's schema, a tool's description — and
leaves attachments out, because a picture is bytes rather than characters.

**The comparison is cancelled in both states, and its code is gone.** §8.3.4 stopped local/API
parallel comparison, so the paragraphs below describe a subsystem that no longer runs: the switch
has no shadow field for a client to set, a saved enable is forced off on every read, and the router
offers no pair in either state (SW04/SW13). The modules that drew, stored, compared and profiled a
pair are deleted, along with the `shadow` block of the diagnostics answer and the pair store the
runtime wired: there is no sampler to switch off, which is a stronger statement than a sampler that
stays off, and the settings field remains only so an old file is read rather than rejected. The
sampling rules below are kept as the record of what was cancelled, not as behaviour: the file,
class and field names in them are the names the cancelled code had, and none of them is read by
this build.

**Shadow samples are drawn, not chosen.** When the owner turns shadow learning on, the local
engine may later be asked the same frozen request the API is answering anyway — after the reply,
never before it, and never with the reply's tools or side effects. Whether a given request is
drawn is a digest of its request id under the cohort seed
(`hyper_agent/adapters/agents/shadow_sampling.py`): `hash()` is salted per process, so a restart
would resample the same request, and a retry would turn a skipped one into a sampled one. Until
the cohort holds 50 comparable pairs the warmup rate applies (1.0), after that the steady rate
(0.1); both are the handoff's starting points, not measurements. The decision carries the rate in
force, so a report divides by the chance each request had of being drawn instead of describing
only the requests that happened to be sampled — the difference between "the local model was fast
and right" and an estimate over the traffic. A skip records which kind it was: the feature being
off, the owner's switch, no attached engine, or the draw.

A drawn pair is then actually run. The router offers it to
`hyper_agent/adapters/agents/shadow_pairs.py` only after the API has answered, for admitted tasks
while routing and shadow collection are enabled and the dial is below 100: a command decision or a dispatch has its own contract, and comparing one needs a
rubric that does not exist yet (H04). The store asks the local engine the frozen request as a task
of its own, so the reply never waits for it, and a request that arrives while one shadow is running
is skipped rather than queued — a queue would only grow into work nobody asked for. One request id
never becomes two pairs (a retry would otherwise weigh twice in any average), the store is bounded
to 200 pairs for a day, and it is in memory only, logging ids and task names and never the owner's
words. Turning the switch off, or detaching the model, cancels the run in flight and drops the
pairs with it, because they belong to a configuration the owner has just left.

**A pair is compared, in the order §18.2 fixes.** The two answers are weighed by
`hyper_agent/adapters/agents/shadow_compare.py` as soon as the local run settles, and the shape comes
from the frozen request rather than from the answers: a JSON pair is compared as an object — the same
keys, each value, numbers as numbers within the Core's tolerance, list order as part of the answer,
and `true` never equal to `1` — an options pair by the option each side put on top, and only when
both maps are over that question's own option set. The verdict is one of three: `equivalent` (the
same answer), `differs` (the two targets disagreed) or `uncomparable` with a short reason
(`needs_rubric`, `different_shape`, `no_reference`, `ambiguous_choice`, `too_deep`). Free text is
always `uncomparable`: two paragraphs have no truth without a registered evaluation task, and "both
are non-empty" is the check §18.4 names as the one not to pass off as validation. A mismatch is never
recorded as the API winning (§18.2), because a mechanical comparison cannot say which answer is
better — that is the rubric's job. An answered run always carries a verdict, and an answer in a shape
this build cannot compare is an answer rather than a failure: charging it to `failed` would make the
local target look unusable for a reason that belongs to the comparison (§18.3). Still absent are the
parts that need a rubric or a contract decision — the reference scores, the
`local_worse`/`independently_better` buckets, the independent anchors, and the judged-over-reference
report a routing decision would read (§18.3, §18.5) — so no switch or rate claims a learning effect
yet.

**A comparison's spend is counted, late, and then the words are forgotten.** Each settled run
reports what it cost — the prompt and completion tokens the local engine counted — and the store
keeps those two sums apart from the pairs (`ShadowCounts.local_input_tokens`, `local_output_tokens`).
The number exists only once the run settles, which is necessarily after the reply it shadowed was
already answered, so it cannot be folded into that reply's accounting; and a re-draw of a request
that already has a pair starts no second run, so nothing is charged twice. Forgetting the pairs —
the switch off, a full store, a day gone by — forgets their text but not what the machine already
spent, because that spend is a fact about this computer rather than a copy of the owner's traffic. A
run that reported nothing (a leg that broke, an engine that does not count) is counted as *unknown*,
never as free: `costed` and `uncosted` are the denominator, so a total from these sums is always a
floor and never an average presented as complete (H05). The four numbers are read back through
`ShadowCoverage` on the diagnostics route, beside the coverage counts and for the same reason: a
counter the store keeps and the status has no field for is a number nobody can act on. None of it is
money — local inference bills no API dollars — so the sums say what a comparison cost the machine,
not what routing saved (§20 B07, B08, B13).

**What switched is countable, and the counts carry no content.** `GET /_local/routing/diagnostics`
reports, per process, how many asks the router saw, which engine was tried first, which one
answered, how many switched and how many failed, with the transport reasons in their own bucket
(`timeout`, `unreachable`, `not-cleared`, `out-of-time`, `error`) and the time of the last one, and
with the four step-2 filters in buckets of their own as well (`too-large` for a request past the
window, `no-media` for a file class the model does not declare, `text-dropped` for an ask whose text
one message cannot show, `too-slow` for a measured leg that cannot answer inside one slice), because
a filter that looks like a failure would make an over-cautious router indistinguishable from a
broken engine. It holds integers and a timestamp and
nothing else — no request ids, labels, prompts or answers — because a diagnostic is what tells a
future report whether a switch happened at all and what the verdict and source were (handoff §16),
not a place to store what the owner said. The counts are process-local and describe, they never
decide: routing reads the dial and readiness, never these counts. The answer carries a `shadow`
block beside them, and it is the one that can say *why there is no sample*: `stored` is how many
pairs were kept, `held`/`pending`/`settled`/`answered`/`failed` follow them through the run,
`equivalent`/`differs`/`uncomparable` say what the comparison found, with `verdict_reasons` naming
why a pair could not be judged, and `skips` is a short reason per request that never got a run —
`routing-off`, `switched-off`, `no-local`, `not-drawn`, `other-task`, `unnamed`. A zero with no
reason would be indistinguishable from a broken shadow, which is exactly what a coverage claim must
not be, so the two switches keep their own meanings in the counting too: the feature switch off
means nothing is routed *or* measured (`routing-off`, handoff §20 R01 — "disable local" stops
routing and shadow tasks alike, §8.2), while with the feature on but its own switch off nothing is
measured either (`switched-off`); only an enabled feature measures, and with no engine attached
every request is counted `no-local` rather than quietly disappearing. The counts are still integers
and words, never a request id, a label, a prompt or an answer, and they are process-local numbers, so
a restart starting at zero cannot change how a reply is answered. A reason is recorded against the
answering leg and a request that both engines refused is counted as failed with the last reason, so
the buckets add up to the asks seen rather than double-counting a switch.

**A sample says which model it is evidence about.** Every settled pair is counted per local
engine, keyed by a short spelling of provider and model (`ollama/qwen3:4b`, gaining `@` and the
first twelve characters of the manifest digest when a managed install resolved one, and reading
`unstated` where the build was never told a name). Beside the coverage counts, `by_local_model`
answers the question the other numbers cannot: whether the sample is evidence about the model
installed now or about one the owner has since swapped. §20 E04 says an old model's profile lapses
rather than inheriting another model's score, and one blended number would be that inheritance, so
each engine keeps its own row and an old model's pairs stay attributed to it. A pair that names no
engine is its own row rather than being spread across the models that happen to be known, and a
failed run stays in the row of the engine that broke, because a run that never answered is evidence
too — counting only answered runs would make an engine that fails half the time look sampled as
often as one that never does. The key is a model name, never content: it is the binding the same
settings view already reports, and no row names a request, a label, a prompt or an answer (H10,
§20 E04).

**A profile is a claim about one model, and today it claims nothing.** The per-engine row says who
a sample is about; `profiles` says what it supports. Each profile is a §18.3 reading of one
engine's settled pairs: the references (requests whose API side was a usable answer in the shape
the request asked for, so a request the API never answered is not in the denominator at all), how
many of those anyone could judge, how many agreed, how many disagreed, how many failed, and how
many nobody could judge yet. Agreement is the share of references that matched, and it is reported
beside its Wilson lower bound (two-sided 95%) rather than alone, so a small sample cannot look like
a trend. A technical failure is a known substitution failure and is judged; a pair nobody could
judge lowers coverage without lowering agreement; a retried request is one case, not two, and a
pair that names no engine is its own row. §10.3 point 4 asks for fifty references, eighty percent
judged coverage, thirty frozen independent anchors and no critical failure before a middle position
may start with the local engine, and each of those that does not hold is named in `blockers` rather
than folded into a score. Three cannot hold in this build: there is no anchor set, no rubric that
could call an answer critically bad (§18.2, §18.4), and no price version that would make the
foreground path's cost known (§20 B14). So `sufficient` is false for every engine — and nothing
gates on it any more: with the middle tier removed (§8.3.4) a profile is a reading, not an admission
rule, and the report changes what a reader can check, never what a reply does.

**The card says what routing did, not only what it is set to do.** *What PPMA
did* turns the diagnostics counters into sentences, in either state of the switch: how many asks went through routing since this
PPMA started, how many of them the local model answered, how many the local model was not asked
about, how many the other engine answered, how many got no answer at all, why the last failure
happened (no answer in time, could not be reached, was not cleared to answer, ran out of time,
returned an error), and, in a sentence of their own, why the local model was passed over before
it was asked at all (an ask past the window it reads, a file class it does not declare, text one
message cannot show, a measured leg too slow for one slice). The first of those counts asks and
not answers: `record` files every routed ask under exactly one of three outcomes, so the number is
`answered_local + answered_api + failed`, and an ask that got no answer at all still went through
routing. Every "of them" in the sentences after it refers to that set. The two kinds never share a
sentence: a filter reported as *Last failure:* would show an over-cautious router as a broken
engine, the distinction the counters already keep above. One consequence is worth knowing when
reading the line: *switched* counts an ask the local model was never given, because its counter
is "answered by other than the first target the switch asks" and a filter removes that target before
any bound starts — the filter's own sentence is what says why. Those asks are counted separately as
well, "the local model was not asked for *n* of them", because the reason list cannot answer how
many there were: when the API then fails, the failure is the reason that gets recorded and the
filter before it leaves no trace in that counter. One of the card's lines is not a count: *the
last ask took n s* is §16's full reply duration, from the router's first send to the answer or to
the last failure — the same instant the interactive bound counts from, so the number can be read
against the bound it had to stay inside. It is about the last ask whatever its outcome, since one
that got no answer still took that long to fail, and for that reason it carries no "of them". It
is neither a model time nor a time to first token: the engine's own queueing is inside it, while
the filters that ran before the first send, and any comparison that once ran after the answer, are
outside, because none of them is part of what the owner waited for. It is written in seconds with
one decimal — whole milliseconds are unreadable on a card, and whole seconds would show a fast local
reply as "0 s". It reads as a record of the process, so it says "since PPMA started" rather than
implying a lifetime total, and it appears only once a routed ask has happened: before that, or
when the counts cannot be read, the card shows no line at all instead of a row of zeroes it cannot
vouch for. The duration line appears the same way, and only once a reply has been timed: an ask
whose time was not measured clears the field rather than leaving an older reply's duration beside
a newer timestamp. A reason this build does not recognize is named rather than hidden, in a
sentence that claims neither kind, because which one it is cannot be known here. The line never says which reply, what was asked or what was answered, because the
counters carry none of that.

**An install is a record with a strict walk, not a request.** `runtime/local_install.py` keeps
the persisted job: `preparing_runtime → downloading → verifying → starting → benchmarking →
ready_unprofiled`, one step at a time, with `paused`, `cancelled` and `failed` branching off. A
step may not be skipped because each phase is a claim about work already done — "verifying" says
the bytes are on disk, "ready_unprofiled" says the service answered the install's own synthetic
checks, and "100% downloaded" is not that claim (§8.4). One job at a time, one idempotency key per
job: a second
click answers the existing job instead of starting a second download. A record found mid-walk when
PPMA starts comes back `paused` with `interrupted` — the old phase is a memory of where the work
stopped, never evidence that it is still running, so the next step re-checks the disk and the
process instead of trusting a flag. Bytes follow the disk, not the record: a resume may report
fewer bytes than were recorded, and an unknown total stays `None` so the GUI shows indeterminate
progress rather than 0%. The record's `install_volume` names the volume the hardware probe
measured — the owner's home — because this build pulls into the runtime's own store, which PPMA
neither chooses nor moves; naming the app's config directory would have pointed a later check at a
volume no model lands on.

**A launch is PPMA's; a reuse is not.** `starting` asks the endpoint for its version first: a service
that answers is reused and nothing is started (D11). Only when nothing answers — and only when the
composition root supplied a launcher — does PPMA start `<runtime> serve` on the endpoint it is
already configured for, so a port held by another service is never launched over: it is reused if it
is a compatible runtime, and reported otherwise. The launch is an argv list handed to `exec`, never a
string handed to a shell, in its own session with no inherited descriptor and its output appended to
`local-runtime.log` beside the install records, so a started runtime outlives the request that asked
for it and holds no terminal (§8.4, D16). `OLLAMA_HOST` names the loopback address and port; the model
store is deliberately left to the daemon's own default, so the owner's existing downloads are shared
rather than pulled a second time, and nothing is deleted (D12). The process is recorded on the job
*before* the health wait, because it exists from the moment it is launched: a start that never answers
still leaves a runtime running, and that record is the only thing that names it.

**Ownership is a claim the host can check, not a flag PPMA keeps.** A pid is reused by the operating
system, so the record also keeps the launch command's name and the host re-reads that process's own
command line before touching it; when the command line cannot be read, the answer is "not mine"
(D11). Stopping is therefore possible only for a process PPMA started *and* can still recognise: a
`DELETE /_local/routing/local` forgets the binding first, under the same lock as every other routing
change, so no send can reach the endpoint once it returns, and only then asks that one process to
exit. It sends `SIGTERM` and waits a bounded five seconds; it never escalates to `SIGKILL`, so a
runtime that ignores the ask is reported as still running rather than forced on the owner's machine.
An instance the owner runs, and one attached from elsewhere, has no handle on the install record and
is never stopped. Detaching stops a service; it deletes no model files. Starting it again is then its own step —
`POST /_local/routing/local/start` restarts a runtime PPMA launched and nothing else, because an
attached service has no handle on any install record: there the route answers with the engine
unchanged rather than claiming a start it did not make. The same route is what a restart uses (§8.1),
so the card offers the one button in the one state a button can leave: `stopped` on a `managed`
engine.

**A restart brings back the service PPMA started, never one it did not.** After the Runtime is up and
the saved choice is read, PPMA asks the host whether the recorded process is still alive; when it is
not, it starts it again exactly as the install walk would, and the record moves to the new pid. Three
things it deliberately does not do: it does not adopt an instance the owner runs, it adds no login
item and no system startup entry, and it neither waits for nor measures the model — a slow start must
not hold the server's own startup, so the probe reports whatever state the engine is in. The two ways
it can end are named rather than smoothed over. A start that worked sets `untested` and says the
engine came back but is not checked yet; a start that failed sets `stopped` and says PPMA started this
runtime before but could not start it again, so the owner can start it by hand or attach one that is
already running. Neither outcome falls through to another engine or another model: a failure is
reported, never substituted (§8.2, D13). A restore cannot fail the server either — the local engine
is the API's fallback, never a precondition for serving — so the whole step is logged and dropped if
it raises.

**Deleting the model is a separate act from forgetting the engine, and it needs proof of ownership.**
`DELETE /_local/routing/local` frees the binding and the process; the bytes stay, because a download
of several gigabytes is not a side effect of pressing Disconnect (D15). `DELETE
/_local/routing/local/model` is the one route that removes them, and it can do so only for a model
PPMA demonstrably fetched: the newest install that finished ready, whose record says the pinned bytes
were **not** already in the store when this install asked for them. That flag is written before the
pull, never after, because after it the store holds the model either way and the question can no
longer be answered — so an install that predates the flag, or one whose runtime would not list its
models at that moment, records `null`, and `null` is read exactly like "someone else's": it is never
turned into permission (D12). A model the owner already had, even at the identical digest, belongs to
whatever runtime they use, and the route says so instead of deleting it. Three ordered refusals keep
the destructive step from being a surprise: an install still walking is refused rather than cancelled,
since that download is the owner's work and killing it to make room would destroy more than it frees;
nothing installed is an answer, not a crash; and a foreign or unknown-origin model is named as not
PPMA's to delete. The order of the write itself is what makes a failure safe: the binding is released
under the routing lock *before* the daemon is asked, so no *new* send can reach the model, and a delete
the runtime refuses leaves routing untouched with a message saying nothing was removed. A send that
started before the release froze the binding it is using, so it keeps streaming, and cutting it off
would fail a reply the owner is waiting for: the delete counts the local sends in flight at the router
— the one place a send starts — and waits for them, bounded by the same thirty seconds an interactive
reply has in total. A send still writing after that has already broken its own bound, so it is
reported — "a local reply is still being written, so the model was not deleted" — rather than deleted
out from under (D15). Shared
blobs survive by the daemon's own accounting — `/api/delete` drops the manifest and only the blobs no
other manifest still references — so a model PPMA fetched from the same base layer as one the owner
keeps costs the owner nothing. The record then moves to `removed`, a finished phase, and the engine
stops only after the bytes are gone: an unmount that failed must never leave the card claiming freed
space. Uninstalling never touches the API engine, its key or its model, so the owner lands on API-only
routing with their settings intact, and the record keeps what the install measured and how many bytes
it took, so the space that was freed can still be explained afterwards.

**The runtime is Ollama on loopback, reached without an opener.** `OllamaRuntime` speaks
`http.client` to `127.0.0.1:11434` rather than an opener built from the environment, which is
stronger than clearing a proxy variable: no `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`, no `no_proxy`
exception and no redirect handler is consulted at all, so neither prompts nor model bytes can be
routed through a proxy and a redirect cannot move a local call somewhere else. Any address that is
not loopback is refused when the client is built. A pull is an NDJSON stream read line by line with
a cap on the line length and the line count, so a broken or hostile daemon cannot grow this process
without bound; progress events carry the runtime's own byte counts and report "unknown" where the
daemon gives none. What a pull answers is the model as the store now holds it, digest included,
because that digest is what a pinned catalog choice is compared against: the stream's "success" is
the daemon's claim, and the store is what a caller can check.

**A model that downloaded is not a model that answers.** After the bytes and the digest, the flow
runs five synthetic checks in one pass: the short question twice, then a JSON object, an
answer-length cap and a long input. They settle four claims that one latency number cannot — that
the model answers at all, that it answers twice so the cold call which loads the weights is told
apart from the warm one, that it returns the JSON object every typed question from the Core arrives
in, that it stops at a cap *and* that the runtime says so, and that a long input still gets an
answer. Every cap is small (16 to 64 tokens) so a runaway generation cannot cost more than the check
it is proving, and the long input is bounded at 4,950 characters of repeated filler — about 1,141
tokens, which is evidence that a real prompt is read, not a measurement of the advertised window.
The window a deployment really reads is a separate question, asked of the daemon rather than proved
by a prompt: it is read back from the load's own report once these checks have loaded the model, and
the router holds asks against it. Timing is PPMA's own wall clock around the whole call, never the
daemon's `total_duration` report.
Nothing the owner wrote is ever sent (D14).

The thinking flag is not a nicety: `qwen3:8b`, the one candidate this build pins, spent all sixteen
tokens of the short question deliberating and returned an empty answer (`done_reason: length`), so
the install failed with `benchmark-failed` on hardware that answers in two seconds, and the same
request with the flag answers "ready". A runtime that ignores the flag is named for that — "reasoned
instead of answering" — rather than reported as a model that said nothing, because the two send an
owner looking in different places. A model that answers *prose* with its whole budget is a third
case: `qwen3:4b` returns its deliberation as text, so every check technically passes while every
reply would spend its budget thinking, and the profile says so instead of pretending the install is
plainly good.

**A profile is measurements and one verdict, never a quality score.** `BenchmarkProfile` keeps each
check with its outcome (`answered`, `unproven`, `refused`, `failed`), its timing and the runtime's
own token counts, plus `cold_seconds`, `warm_seconds` and at most one sentence of advice. A count
the runtime does not report is missing, not zero, so the answer-length check reads `unproven` rather
than passed: "not assessed" is never "it held". The verdict is the only judgement:
`ready`, `slow` (a warm answer past ten seconds — the handoff's target, which is a reporting
threshold and not a rejection), `limited` (it works, but not for the shape or the cap this app
needs) and `unsuitable` (it did not answer what an install must prove). Only `unsuitable` ends the
install, with `benchmark-failed`; `slow` and `limited` finish it, because §8.4 counts a passed
technical verification as a successful install and D13 asks only that such a model not be presented
as normally admitted. The advice names a lighter model for the resource-shaped failures — it did not
answer, it was slow, the service went away — and only another model for a wrong answer shape such as
prose where a JSON object was asked for; either way it says in the same sentence that PPMA downloads
one only if the owner chooses it, because the install never fetches a replacement by itself.

Memory is the one thing this flow does not measure. A loopback runtime reports no such number, so
the profile records only what it observed: `named_by_runtime` when the runtime's own words name a
shortage (`out of memory`, `cannot allocate`, `killed`, …), `service_lost` when the connection died
mid-run — how a killed model process looks from outside — `unknown` for a failure this build cannot
attribute, and `none_observed`, which claims only that these five short calls did not run out.
Nothing in the record may be read as "this machine has room for a real request" (D05, D13).

The GUI renders the profile as enums and numbers rather than the advice sentence: the verdict and
the per-check notes are translated into the owner's language, the warm timing is shown next to the
cold probe, and the tokens the long-input check actually read are shown next to what the publisher
advertises for that model. A check that answered adds no line — the phase already says the model
worked — and a job that failed shows its one reason without a verdict on top of a run that never
finished.

**One runner steps the record, and a stop is not a failure.** `InstallRunner` walks a job one phase
at a time over the runtime port, and every phase is entered only after the one before it was
*proved*: the download is followed by a check that the store holds the pinned digest, `starting` is
followed by a check that the service answers and still holds the model, and `benchmarking` walks the
five synthetic checks, recording each one as it comes so a check that fails keeps the ones before it
on the record. A runtime error becomes a recorded reason chosen by the phase it happened in —
`runtime-missing`, `download-failed`, `verify-failed`, `start-failed`, `benchmark-failed` — with one
bounded sentence for the owner, never a stack trace. A pause or a cancel raised from the GUI aborts
the transfer through the progress callback instead of being reported as a failure, and the bytes
already written stay on disk for the next attempt. A digest is compared on its hex bytes, so
`sha256:abc` and `abc` are the same manifest, and a tag without an explicit `:latest` matches the
spelling the runtime stores. Blocking calls run in a worker thread, so the loop that accepted the
job is never held for the length of a download. `starting` prefers what is already there: the runner
launches nothing when the endpoint answers, and claims nothing about a process it did not start.

**The settings page carries one switch.** *Configure your model* shows one «Model preference»
card under the Main agent: the switch «本地优先 / Local first», a sentence for each of its two
states (*tries the local model first; if it fails, PPMA goes to the API engine* / *off: PPMA
answers from the API engine only*), and the local engine's technical state in plain words (not
installed, not checked, connected, disconnected, stopped). There is no thumb, no «API only» end, no
percentage and no second switch: §8.3.1 removed the graded preference, so a control that could
express a middle position would be a tier the router no longer has. The control is a native
checkbox inside its own label, so it is reachable from the keyboard, toggles with Space, and takes
its name from the label rather than from a reference to a node the card no longer draws; the card
sends the boolean it holds. The PUT answers the view PPMA
kept, so the box always shows what routing will actually do, and a refused save
leaves the control where it was with the reason beside it. A PPMA that is not connected answers no
routing view at all: the card then offers nothing to save and says so, instead of showing an
invented state. An older saved config shows its `migration_required` note with one explicit
«Save this preference» button, because the older dial's ends meant something else than the switch.

**The same card offers the install, and a candidate is a name with its cost.** Below the switch the
card lists what this machine could install: at most three candidates, each a tier name, the model
tag, the download size and the publisher's memory suggestion, plus «Not tried on this machine yet»
while no measurement exists. A candidate this build has not pinned a digest for would still appear,
with the sentence that PPMA cannot install it yet and a disabled button: the honest answer is a
visible refusal, not a hidden row that makes the machine look unable to install anything. None of the
three shipped candidates is in that state — each carries its pinned digest — so that branch guards a
future entry rather than warning the owner today. The download figure is that manifest's own total,
the bytes a pull reports, while the memory figure is the publisher's guidance for the weights and
never a measurement of this machine; the card says which is which.

An open job is one row that reports the phase in words («Downloading the model», «Checking what was
downloaded», «Asking it one test question», …), the bytes that landed against the manifest total, and
a progress bar only when a total exists: a manifest without a size leaves the card saying what landed
instead of drawing a bar of nothing. The one action offered follows the phase — «Stop the download»
while it runs, «Continue» when paused — so the card cannot ask for something the record would refuse.
A finished job reads «Downloaded and checked» with the test-answer time, states that it is not
attached to routing yet, and offers «Install and enable» — the last step, after which the row says
«This is your local engine» and offers the step no more, because repeating it would be a no-op
dressed as an action. A failed one names one bounded reason and then the runtime's own sentence;
a reason this build does not know is reported as PPMA's own («It did not finish») rather than hidden
or forwarded whole. While a job runs the page polls its record once a second, and only while the
document is visible and PPMA is connected, so a background tab costs no requests. Whether a finished
job counts as attached is read from the routing view (the bound model is this job's model), not from
a flag the page remembers, so a page reloaded an hour later shows the same truth.

Nothing on this card downloads on its own: opening the page lists candidates and reads the last job,
and a download starts only from the button the owner presses.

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

### Local installation buttons and estimated API tokens avoided (#773)

The GUI client gives downloading a new model (`localInstall.start(payload)`) and restarting an
existing managed runtime (`localInstall.startLocal()`) different method names. They send
`POST /_local/routing/local/install` with the selected catalog/snapshot/idempotency key and
`POST /_local/routing/local/start` without an install payload, respectively. A duplicate object
key would silently replace the installer with the restart action; rendered-button tests execute
the real client and check the method, path, payload and owner header.

The local-model selector is a dropdown over reviewed candidates, matching verified install
records, and the active binding. It marks current, installed and not installed separately and
shows one candidate's details at a time. Choosing an option is a draft: the current-model/status
row continues to name the saved engine until **Use this model** succeeds. Switching a verified
download reuses the existing install-attach endpoint, which rechecks its digest and runtime;
it neither downloads again nor moves the local-first switch. A refused change keeps the
previous binding visible. **Refresh status** uses the existing non-generating local probe.
Busy installs/saves disable the selector and switch action; keyboard focus survives redraws.
No new shared port, model-target API, arbitrary runtime discovery or Core router is introduced.
When PPMA cannot remove a model, the settings page omits the redundant ownership/storage block
and its no-action warning. The current-model selector still identifies the model; verified owned
downloads retain the existing deletion controls and confirmation.

The home screen's bottom-right token dock adds **Local saved**, marked with `≈` before the value.
At the owner's request the dock stays compact: Session, Total and Local saved are numeric rows;
only short unknown/stale indicators appear. No parenthesized estimate label or instructional
paragraph appears; detailed accounting rules stay in this spec. The value remains an estimate.
`/_local/status` supplies `inference.local_savings`: `estimated_api_tokens_saved`,
`local_only_answers`, and `unestimated_answers`. The router only records a direct live local
answer when an actual HTTP API peer exists and no API attempt was made. API-first answers,
API-outage backups, local failures followed by API, shadow runs and cassette replay add no savings.
Single-call reported local input plus output tokens estimate the avoided API work; missing/zero
usage defaults or multiple-call repair/retry totals add an unestimated answer instead. The dock
shows that coverage gap and never deducts an estimate from actual Session/Total usage.

These counters start at zero with PPMA and remain cumulative for that process, independent of the
browser's main-engine session baseline. They are diagnostic metadata only, not business memory,
calibration, API billing or a quality score. Local/API tokenizers and cache prices differ; an
avoided-call estimate is not proof of monetary savings. An older/malformed payload hides this row;
a failed poll keeps the last value visibly stale. Savings use the existing status poll.

### Live local-runtime resources in the home dock (#773)

The same bottom-right dock adds one compact **Local runtime** row: **CPU 12.5% · RAM 1.5 GB**.
No local binding hides the row. A backend-owned sampler observes the configured loopback Ollama
listener and all its descendant processes about every two seconds, on a worker thread. On macOS
and Linux it uses `lsof` for the endpoint's listener and `ps` for process CPU time and RSS; missing
tools, permissions, an ambiguous listener, or an unsupported provider/platform leave values unknown.
The observer never starts, stops, loads, probes, generates with or removes a model.

CPU is the summed **CPU-time delta divided by elapsed monotonic time**, with **100% = one logical
core** (values above 100% are valid). RSS is the sum of measured resident process bytes, including
the daemon's overhead and loaded runner(s). It is neither the on-disk model size nor a separate GPU
allocation counter. Shared mappings may be counted in each process; on Apple unified memory, RSS
is not a complete CPU+GPU memory accounting. A shared Ollama service includes other clients/models;
these service-level readings cannot truthfully attribute their activity to PPMA's chosen model
alone. When no runner is loaded, only the daemon's measured overhead remains. The label therefore
says **Local runtime**, not a claim of isolated per-model resource use.

`GET /_local/metrics/local-runtime` is read-only, loopback/owner-only and outside the north
contract. It reads the sampler's cache, without running OS work, the heavy status report or any
inference in the request. Its `local_runtime` object carries `model`, `status`, `cpu_percent`,
`memory_bytes`, `sampled_at`, `scope: runtime_process_tree`, `cpu_basis: one_core` and
`memory_basis: rss`. An absent binding/collector returns `null`. First CPU readings and a changed
process set/identity require a new baseline; a failed observation clears both gauges, and cache
older than six seconds is stale. Switching/detaching immediately invalidates an old sample, even
while an OS read is in flight. Nothing persists or changes Core memory, routing policy or ports.

The browser polls this cheap endpoint every two seconds, separately from the existing 30-second
token/status poll. Missing/invalid/stale values display **—**, never a fabricated zero or a retained
old reading. A real measured zero remains zero. Requests time out after 1.5 seconds; model changes
invalidate the UI's old reading, and unmounting cancels requests/timers/listeners. The numeric row
also works before any tokens are reported. Memory uses binary MB/GB (1024-based). The server starts
and drains the single sampler with its lifespan. Unit/API/GUI tests use fake OS reads and no model
calls; real macOS verification is recorded separately from untested platforms.

### Native local task routing, context and speed (ADR-0052)

The `local-tasks-v2` policy is default-off; old policies require saving the preserved preference.
Ollama bindings use asynchronous native `/api/chat` with `trust_env=false`, redirects disabled,
bounded NDJSON bodies/events, and one shared cancellable local slot. They request `num_ctx` per
call; native `request_context_tokens` is separate from the old installation window/room. A reviewed
40K/32K/16K/8K/4K selection must fit weights, KV geometry and runtime/slot headroom within 80% of RAM.
Unknown model/RAM uses 4K. Reserve output budget plus 512 tokens within the requested window;
background admission needs a known window of at least 8K. Unsupported media or input stays on
API; an unqualified local-only background ask refuses before egress. HyperAgent never trims Core
context. External compatibility providers keep their existing transport and install measurements.

Native usage uses `prompt_eval_count`/`eval_count`. The home dock adds one numeric **Local speed**
row, `21.9 tokens/s`, computed only from that call's final `eval_count / (eval_duration / 1e9)`.
It is latest completed generation speed, may include runtime reasoning tokens, expires after ten
minutes, and resets on failure/model change; unknown is `— tokens/s`. The two-second cached
resource endpoint adds `tokens_per_second`, `speed_sampled_at`, `speed_source` and `generating`.
Polling never starts inference. CPU/RSS still describe the whole listener process tree.

Per-task tally rows add separate live/replay input/output totals. Physical calls and reported
usage include repaired/fallback legs; a failed transport may leave usage unreported. Savings remain
an avoided-API-token proxy and never claim exact money or correctness. The policy is
`local-first-switch-v4` (ADR-0052 Amendment 3): one switch, no 1–99 positions and no learned
promotion, because admission no longer consults a quality profile or a price forecast.
The detailed failure matrix, Core boundaries, state/recovery and test contract live in ADR-0052.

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



### Conversation context cost (#1649)

[ADR-0052 Amendment 1](../adr/0052-optional-local-model-task-routing.md#amendment-1--core-owned-conversation-context-and-token-cost-1649-2026-10-27)
specifies the Core reply view: standalone greetings omit memory, recent file artifacts and Mission
listings; clearly targeted factual turns use a bounded relevant view, retaining complete
required/linked/oversized sources and marking partial scope. Broad/temporal/unmatched turns retain
the complete view rather than guessing scope.
This precedes both API/local inference and does not change ingestion, Commander or action rights.
Native reviewed context choices include 40,960 where catalog and RAM fit allow it. A large user
turn or necessary source can still exceed a local window; no silent truncation is introduced.

### Local-first Core coverage and background wait (#1672)

ADR-0047 Amendment 2 supersedes the v2 three-task rollout with `local-first-core-v3`; ADR-0052
Amendment 3 then replaces that policy's dial with one switch and names the result
`local-first-switch-v4`. What both share is the cohort: on
tries local for conversation, gate, extraction, owner intake and Commander decide. Unknown/failed
task classes remain on their existing path and appear as `not-qualified` in diagnostics; all
Core asks count toward the observed API share. Missions remain outside the chat router.
`local_background_deadline_seconds` is an optional positive limit up to 1800 seconds; `null`
uses the deployment default and an explicit null update resets it. The owner selected 300 for
local-first background asks that have neither a caller budget nor deadline. Interactive stays
120 seconds; explicit budgets/deadlines and API-only behavior are preserved. Native queued
conversation takes the next free slot, without preemption or fresh time.

Core's 6K soft views preserve complete required evidence above budget; intake known-verb
bindings are part of its JSON contract. Native hybrid Qwen3 maps low/medium to non-thinking
and high/xhigh to thinking; this is an explicit approximation, tested separately from API
effort. A failed native completion no longer erases a recent measured speed. The visible
settings sheet refreshes routing/counts without replacing edits and checks local reachability
by listing models every five seconds. This costs no inference tokens. Historical skip wording
and `not-qualified` distinguish capacity/quality scope from a crashed runtime.
