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

The flag is never remembered or implied by an earlier link. `create_note` refuses an existing
path. `update_note` refuses a note that changed since the last scan, so a user's concurrent edit is
not overwritten. Both tools stay within selected vaults, existing ordinary directories and the
configured byte cap; traversal, hidden/private paths, symlinks and junctions are refused.

Replacing a note cannot be undone, so it does not run unasked by default: when the execution policy
routes the write to a person, the question appears in the PPMA desktop app, and Allow applies the
write while Don't allow leaves the note alone. With no dialog surface — the desktop app is not
running, or you start the connector with --no-dialogs — nobody can answer, so the write is refused
immediately ("confirmation required, but this app cannot ask the user" in the command's outcome)
instead of waiting out its deadline in silence.

Repeat --vault PATH to opt in to another vault. The connector binds only to loopback and appears in
PPMA's Link your apps flow. It does not discover vaults automatically. Use --check to count eligible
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
