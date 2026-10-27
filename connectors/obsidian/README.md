# Obsidian — local notes, read-only by default

The standalone obsidian connector reports bounded, traceable knowledge-change events from
explicitly selected Markdown vaults. PPMA's Core decides what to remember or suggest. The default
manifest has no write tools. The owner may opt in at each start to bounded note creation and
updates; rename and deletion remain unavailable (#1521).

## Run on Windows

From a PPMA checkout in PowerShell:

~~~powershell
uv run --project connectors/obsidian ppma-obsidian --vault 'D:\Notes\My Vault'
~~~

To let PPMA create new notes and replace already observed notes, restart the connector with the
explicit write flag:

~~~powershell
uv run --project connectors/obsidian ppma-obsidian --vault 'D:\Notes\My Vault' --allow-writes
~~~

There is **no Obsidian GUI "Allow writing" switch** for this connector. The opt-in is
`--allow-writes` on the **PPMA connector process** each time it starts. After restarting, the
linked app's display name should be `Obsidian (writes enabled)`; otherwise PPMA is still
seeing the read-only mode. A prompt, notification, or user request alone is not a write
confirmation.

A write PPMA is not sure enough about waits for you (#1607). Replacing a note cannot be undone, so
`obsidian.update_note` runs on its own only at confidence 0.85 or more; below that, PPMA's question
window opens (the PPMA desktop app on Windows or macOS) naming the note and vault, with a bounded
diff of what would change. **Allow** writes it, **Don't allow** writes nothing, **Ask me later**
asks again in ten minutes, and closing the window leaves the question open. If you edit the note
while the question is open, Allow writes nothing and the outcome says the note changed after you
reviewed it. Without the desktop app (or with `--no-dialogs`) on Windows nobody is asked, and the
write expires unrun.

PPMA learns which vaults it may write into from the connector itself (#1691): with writes
enabled, each write tool names the selected vaults as `label = vault_id`, `vault_id` may be
omitted when exactly one vault is selected and a vault's label is accepted in its place, and
every note event carries the vault's `vault_label`. PPMA never needs to ask you which vault
you selected, and cannot pick one you did not.

When `obsidian.create_note` or `obsidian.update_note` actually finishes, its command outcome
returns the selected vault label and vault-relative `.md` path, SHA-256 content hash and
`verified_on_disk: true` **only after a bounded read-back of the landed file**. The receipt
proves bytes at that path at that instant, not that Obsidian has refreshed its file explorer.
A failed or missing command outcome must never be presented as "written". The paired
`/_obsidian/status` route also reports `writes_enabled`, vault labels and scan freshness,
without dumping content or full local filesystem paths.

To check a note you believe PPMA created, use the actual approved vault and the returned
relative path in PowerShell (replace these examples; do not copy them as your real vault):

~~~powershell
$vault = 'D:\Notes\My Vault'
$relative = 'PPMA\created.md'
Test-Path -LiteralPath (Join-Path $vault $relative)
Get-Content -LiteralPath (Join-Path $vault $relative) -Encoding utf8
~~~

If the file exists but is not in Obsidian's explorer, confirm Obsidian is showing that
same vault and reopen/switch the vault. If it does not exist, inspect the PPMA
`command.outcome` and connector mode first: never retry an uncertain create blindly,
because an interrupted write may already have landed.

The flag is never remembered or implied by an earlier link. `create_note` refuses an existing
path. `update_note` refuses a note that changed since the last scan, so a user's concurrent edit is
not overwritten. Both tools stay within selected vaults, existing ordinary directories and the
configured byte cap; traversal, hidden/private paths, symlinks and junctions are refused.

Repeat --vault PATH to opt in to another vault, or add and remove vaults from PPMA once the
connector is linked (*Select vaults from PPMA*, below). The connector binds only to loopback and
appears in PPMA's Link your apps flow. It does not discover vaults automatically. Use --check to count eligible
Markdown files without starting the connector or emitting events:

~~~powershell
uv run --project connectors/obsidian ppma-obsidian --vault 'D:\Notes\My Vault' --check
~~~

The default scan limit is 5,000 Markdown files and 1,000,000 bytes per note. Raise the limits
explicitly only if the selected vault needs it; raising the per-note byte cap re-opens notes the
earlier cap had cached as excluded.
Exclusion patterns may be repeated with --exclude.
The scanner honors conservative .gitignore exclusions, skips hidden files and directories,
.obsidian, .trash, .git, node_modules, and all symlinks. A directory pattern with no slash excludes
that directory at any depth; a leading or embedded slash anchors the pattern to the directory of the
ignore file that declares it, and either form may contain globs. Ignore negations never re-include a
path.
An unreadable directory or an exceeded file-count bound fails the whole scan without advancing the
cursor, rather than producing mass false deletions.

## Run on macOS

Install the connector as its own tool with PPMA's installer, then turn it on for the vault you
choose (#1686):

~~~bash
PPMA_CONNECTORS=obsidian sh scripts/install.sh
ppma-obsidian --vault ~/Documents/"Obsidian Vault" --allow-writes --login on
~~~

`--login on` adds the vault to the saved list (below) and saves the command's limits,
`--allow-writes` and `--no-dialogs` as a per-user LaunchAgent,
`~/Library/LaunchAgents/com.ppma.connector.obsidian.login.plist`, which starts the connector now,
at every login and again whenever it stops; its log is `~/Library/Logs/ppma-obsidian.log`. The
command names no vault: the connector runs on the saved list, so once a vault is saved
`--login on` needs no `--vault`, and a vault you remove in PPMA stays removed at the next login.
Nothing is implied: a flag is in the saved command only because you put it there, and a vault
that does not exist is refused before anything is written. `--login off` stops the connector and
removes the command; `--login refresh` restarts the saved command on new code, which a PPMA
upgrade (`sh scripts/install.sh`) does for you (a command saved before #1702, which still names
its vaults, has them moved into the saved list first). Then link it in PPMA's *Link your apps*; with
`--allow-writes` the linked app is called *Obsidian* and a write PPMA is not sure enough about
opens PPMA's question window on this Mac, as below.

## Select vaults from PPMA (#1702)

The selected vaults are a saved list in the connector's data directory (`config.json`, readable by
you only), not something it discovers: it never reads Obsidian's own configuration or looks for
vaults. `--vault PATH` adds to the list, and a start with no `--vault` runs the saved vaults; with
nothing saved and none given the connector exits and says so.

Once the connector is linked, PPMA's *Configure app* → **Obsidian** → *Vaults* lists the selected
vaults, with **Add a folder** and a remove button on each, exactly like the Git connector's
*Repositories* (#663). A request goes PPMA `/_local/apps/obsidian/folders` → the bridge (which
holds the pairing key) → the connector's `/_ppma/folders` routes on its pairing port, behind that
key. An added vault is checked the way `--vault` checks one — it exists, is a directory, resolves to
a vault not already selected, and holds at most `--max-files` Markdown files (the count is logged) —
and refused with the reason otherwise; the vault is then scanned from the next poll on, with
this run's limits and flags, and its notes are reported as `note_observed`. A removed vault emits
nothing more; its cursor stays in the connector's own `app.db`, so selecting it again continues
where it left off. The last vault cannot be removed: unlink the app to stop sensing. With
`--allow-writes` the manifest is re-sent on every change, so the write tools name exactly the
vaults selected now (#1691). `--allow-writes` itself stays a flag of the connector process: there
is no write switch in PPMA, and adding a vault from PPMA never enables writes.

## Privacy and data flow

- Vault selection is explicit. No parent/sibling traversal, vault discovery, Obsidian configuration
  reads, network calls or credentials. Vault writes happen only after `--allow-writes`, through the
  two declared tools and the same app-side execution policy as other PPMA commands.
- Only Markdown notes are considered. Frontmatter marked private: true, ppma_private: true,
  exclude_from_ppma: true, YAML-tagged private, or tagged #private is excluded. Obvious Private,
  Secrets, and Confidential path segments/names are also excluded. Files hidden by ignore rules or symlink
  boundaries are not followed.
- Note bodies are read locally to compute a content hash and parse explicit tags and links. Full
  bodies and hashes stay local. Event excerpts are off by default; --include-excerpts opts in to a
  redacted excerpt of at most 800 characters, with fenced code omitted. Common key/token/secret/
  password fields — including plurals, underscore-prefixed names such as openai_api_key or
  db_password and quoted JSON/config names such as `"api_key"` or `{"key": ...}` — and whole
  authorization headers
  (Bearer and every other scheme, quoted or not) are redacted, value to end of line, before an
  excerpt is emitted.
- Events carry the relative path, stable note identity, modification time, explicit tags and
  Markdown/Wikilinks. Link and tag relations are emitted only when the source text supports them;
  each includes the physical source line number, the note's own path as its source, and only its
  bounded, redacted link/tag token as evidence (not unrelated text on that line). No model-derived
  concept is claimed.
- All event types are labelled personal under PPMA's flow policy. PPMA's existing app/engine
  clearance rules still decide where that data may flow. There is no implicit whole-vault prompt.
- A successful create/update is sensed through the normal event path and carries the causing
  command id. Full note content enters the connector only as that explicitly issued command; the
  later event remains bounded metadata unless excerpts were separately enabled.
- Initial files are reported as note_observed at their original modification times. File changes
  require two stable polls, unchanged content is not re-reported, missing paths require two scans,
  and the snapshot plus queued events commit atomically to the SDK outbox. A stable note identity
  survives renames where the filesystem identity or a unique content fingerprint permits matching.
  A rename that only changes a path's letter case keeps the note's identity on a case-insensitive
  Windows or macOS filesystem, including when an editor or sync client replaces the file in the
  same poll. Rename and deletion events use detection time; note `modified_at`
  stays the original content timestamp. Idle scans do not rewrite unchanged SQLite snapshots;
  stable exclusions are cached (keyed to the byte cap that produced them), and transient read
  failures retry with bounded backoff. Changing --include-excerpts or the per-note byte cap
  rewrites the snapshot without reporting the unchanged notes as edited.

The pairing-key-protected /_obsidian/status route reports link/connection state, the last scan in
which every vault succeeded, per-vault counts and each vault's last error, plus the most recent
error, without returning note content. A vault that fails to scan is reported for that vault alone:
the other selected vaults keep polling at their normal interval. The connector stores only
its bounded cursor/snapshot and optional excerpts in its own SDK app.db, outside the vault. Deleting
a note is reported with detection time because the source cannot provide
the exact deletion time. A real Windows + Obsidian run with a throwaway vault is still required for
the platform acceptance; PR CI uses temporary directories and makes no network or model calls.
