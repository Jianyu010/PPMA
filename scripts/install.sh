#!/bin/sh
# One-step install for PPMA (#284): the `ppma` backend plus the PPMA desktop app.
#
#   curl -fsSL <raw URL of this file> | sh            # once the repo is public
#   gh api repos/Jianyu010/PPMA/contents/scripts/install.sh -H 'Accept: application/vnd.github.raw' | sh
#   sh scripts/install.sh                             # from a checkout
#   ... | sh -s -- --uninstall                        # uninstall the same way
#
# What it does (macOS and Linux; Windows is install.ps1, planned):
#   1. installs uv if it is missing (astral.sh's official installer);
#   2. fetches PPMA (gh, then git over ssh, while the repo is private) and installs the `ppma`
#      command with `uv tool install` (its own Python; nothing touches the system Python);
#   3. downloads the official Electron runtime, checks its SHA-256, and puts the desktop shell
#      in it: ~/Applications/PPMA.app (macOS) or ~/.local/share/ppma/desktop + a menu entry (Linux);
#   4. writes ~/.config/ppma/desktop.json and opens PPMA.
#
# Options (environment):
#   PPMA_CHANNEL=nightly the newest nightly build, the newest `ppma-vX.Y.Z` tag: a commit that
#                        passed the full nightly (ADR-0021 Amendments 14 and 19; default), or a
#                        stable release when it is newer.
#   PPMA_CHANNEL=stable  the newest stable version, the newest `ppma-vX.Y.0` tag (ADR-0021
#                        Amendment 4). Until the first tag exists it installs `main`, with a warning.
#   PPMA_CHANNEL=main    the rolling version: `main` as it is now
#   PPMA_REF=<ref>       pin an exact branch or tag instead of a channel
#   PPMA_SOURCE=<path>   install from a local checkout instead of fetching (development)
#   PPMA_REPO=<repo>     owner/name on GitHub (default: Jianyu010/PPMA)
#   PPMA_PORT=<port>     loopback port PPMA listens on (default: 8765)
#   PPMA_NO_OPEN=1       don't open PPMA at the end
#   PPMA_CONNECTORS="eventkit code obsidian"
#                        also install these standalone connectors, each as its own tool (#627,
#                        ADR-0037). Login-start connectors are configured on macOS; Obsidian
#                        starts at login once `ppma-obsidian --vault PATH --login on` saved its
#                        vaults (#1686), Anki is manual-start because its decks must be explicitly
#                        selected. Installed connectors upgrade on every re-run.
# Flags:
#   --uninstall          remove the app, the `ppma` command and standalone connectors; keeps
#                        ~/.config/ppma and your data (also each connector's data and link)
#   --print-ref          print the channel and the ref it would install, then stop (no install)
#
# Re-running upgrades in place, within the channel. Your data and settings are never touched.
# desktop.json records the channel, ref, version and exact commit installed (a rolling install
# is told apart by its commit), and the desktop app's tray re-runs this script for its channel.
# Once it has the source, this script hands over to that source's own installer when it differs
# (#659), so a step added to the installer applies on the first update that brings it.

set -eu

ELECTRON_VERSION="44.4.5"
REPO="${PPMA_REPO:-Jianyu010/PPMA}"
CHANNEL="${PPMA_CHANNEL:-nightly}"
PORT="${PPMA_PORT:-8765}"
CONFIG_DIR="$HOME/.config/ppma"
CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/ppma"
BUNDLE_ID="com.thinkflowlab.ppma"

say() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "$1 is required but not installed"; }

OS="$(uname -s)"
ARCH="$(uname -m)"
case "$OS" in
  Darwin) PLATFORM=darwin; APP_DIR="$HOME/Applications/PPMA.app" ;;
  Linux) PLATFORM=linux; APP_DIR="$HOME/.local/share/ppma/desktop" ;;
  *) die "unsupported system: $OS (Windows: use install.ps1)" ;;
esac
case "$ARCH" in
  arm64 | aarch64) EARCH=arm64 ;;
  x86_64 | amd64) EARCH=x64 ;;
  *) die "unsupported CPU: $ARCH" ;;
esac

# ------------------------------------------------------------------ uninstall

if [ "${1:-}" = "--uninstall" ]; then
  say "Removing the PPMA app"
  if [ "$PLATFORM" = darwin ]; then
    osascript -e 'quit app "PPMA"' >/dev/null 2>&1 || true
  else
    # SIGTERM makes the shell quit properly, which stops the PPMA it started.
    pkill -TERM -f "$APP_DIR/electron" 2>/dev/null || true
    sleep 2
    rm -f "$HOME/.local/share/applications/ppma.desktop" "$HOME/.local/bin/ppma-app"
  fi
  rm -rf "$APP_DIR"
  if command -v uv >/dev/null 2>&1; then
    # Standalone connectors (#627): stop each one's login agent, then remove its tool.
    for dist in $(uv tool list 2>/dev/null | sed -n 's/^\(ppma-connector-[a-z0-9-]*\) v.*/\1/p'); do
      name="${dist#ppma-connector-}"
      say "Removing the $name connector (its data and link are kept)"
      case "$name" in
        # A manual-start connector has no login agent, so --login would be a usage error.
        anki) ;;
        *)
          if [ "$PLATFORM" = darwin ] && [ -x "$(uv tool dir --bin)/ppma-$name" ]; then
            "$(uv tool dir --bin)/ppma-$name" --login off || warn "could not stop the $name connector"
          fi
          ;;
      esac
      uv tool uninstall "$dist" >/dev/null 2>&1 || warn "could not remove $dist"
    done
    say "Removing the ppma command"
    uv tool uninstall ppma >/dev/null 2>&1 || true
  fi
  # desktop.json holds the port, auth mode and the app's own settings; keep it as promised (#344).
  say "Done. Your settings and data in $CONFIG_DIR were kept; delete that folder to remove them too."
  exit 0
fi

# ------------------------------------------------------------------ channel -> ref

# The hand-over's state (#659) is this run's only: kept in shell variables and taken out of the
# environment, so the app this run opens (and its tray's next update) never inherits it.
HANDED_OVER="${PPMA_HANDED_OVER:-}"
HANDOVER_SRC="${PPMA_HANDOVER_SRC:-}"
HANDOVER_CHANNEL="${PPMA_HANDOVER_CHANNEL:-}"
HANDOVER_REF="${PPMA_HANDOVER_REF:-}"
unset PPMA_HANDED_OVER PPMA_HANDOVER_SRC PPMA_HANDOVER_CHANNEL PPMA_HANDOVER_REF

# The ppma-v* tag names on GitHub, one per line, with the access the clone below uses (gh, then
# git over https, then git over ssh, while the repo is private). Fails when none can read it.
remote_tags() {
  if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
    gh api "repos/$REPO/git/matching-refs/tags/ppma-v" --jq '.[].ref' && return 0
  fi
  if command -v git >/dev/null 2>&1; then
    GIT_TERMINAL_PROMPT=0 git ls-remote --tags --refs "https://github.com/$REPO.git" 'ppma-v*' 2>/dev/null ||
      git ls-remote --tags --refs "git@github.com:$REPO.git" 'ppma-v*' 2>/dev/null ||
      return 1
  else
    return 1
  fi
}

# The newest version tag (highest X.Y.Z, stable or nightly), or nothing when there is none yet.
newest_tag() {
  sed -n 's|.*refs/tags/ppma-v\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)$|\1|p' |
    sort -t. -k1,1n -k2,2n -k3,3n | tail -n 1 | sed 's/^/ppma-v/'
}

# The newest stable tag: stable means X.Y.0 only (a patch above 0 is a nightly, ADR-0021
# Amendment 14), or nothing when there is none yet.
newest_stable() {
  grep -E 'refs/tags/ppma-v[0-9]+\.[0-9]+\.0$' | newest_tag
}

if [ -n "$HANDOVER_SRC" ]; then
  # Handed over by the installer that fetched this source (#659): its channel and ref stand.
  CHANNEL="$HANDOVER_CHANNEL"
  REF="$HANDOVER_REF"
  case "$CHANNEL" in
    stable | nightly | main | ref) [ -n "$REF" ] || die "handed over without a ref (channel $CHANNEL)" ;;
    source) ;;
    *) die "handed over with an unknown channel '$CHANNEL'" ;;
  esac
elif [ -n "${PPMA_SOURCE:-}" ]; then
  CHANNEL=source
  REF=""
elif [ -n "${PPMA_REF:-}" ]; then
  CHANNEL=ref
  REF="$PPMA_REF"
else
  case "$CHANNEL" in
    main) REF=main ;;
    stable)
      tags="$(remote_tags)" ||
        die "couldn't list $REPO's tags. While the repo is private you need GitHub access: 'gh auth login' or an ssh key."
      REF="$(printf '%s\n' "$tags" | newest_stable)"
      if [ -z "$REF" ]; then
        warn "no stable version (ppma-v* tag) yet; installing the rolling version (main) instead"
        REF=main
      fi
      ;;
    nightly)
      tags="$(remote_tags)" ||
        die "couldn't list $REPO's tags. While the repo is private you need GitHub access: 'gh auth login' or an ssh key."
      REF="$(printf '%s\n' "$tags" | newest_tag)"
      if [ -z "$REF" ]; then
        warn "no nightly or stable version (ppma-v* tag) yet; installing the rolling version (main) instead"
        REF=main
      fi
      ;;
    *) die "unknown PPMA_CHANNEL '$CHANNEL' (stable, nightly or main)" ;;
  esac
fi

if [ "${1:-}" = "--print-ref" ]; then
  printf '%s %s\n' "$CHANNEL" "$REF"
  exit 0
fi

# ------------------------------------------------------------------ 1. fetch PPMA

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT INT TERM

if [ -n "$HANDOVER_SRC" ]; then
  SRC="$HANDOVER_SRC"
elif [ -n "${PPMA_SOURCE:-}" ]; then
  SRC="$(cd "$PPMA_SOURCE" && pwd)"
  say "Using PPMA from $SRC"
else
  SRC="$WORK/ppma"
  say "Fetching PPMA ($REPO@$REF, channel: $CHANNEL)"
  if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
    gh repo clone "$REPO" "$SRC" -- --quiet --depth 1 --branch "$REF"
  elif GIT_TERMINAL_PROMPT=0 git clone --quiet --depth 1 --branch "$REF" "https://github.com/$REPO.git" "$SRC" 2>/dev/null; then
    :
  else
    need git
    git clone --quiet --depth 1 --branch "$REF" "git@github.com:$REPO.git" "$SRC" ||
      die "couldn't fetch $REPO. While the repo is private you need GitHub access: 'gh auth login' or an ssh key."
  fi
fi

# Hand over to the installer of the version being installed (#659). The tray's Update runs the
# installer the installed version came with (on stdin, so it is no file to compare): without this,
# a step added since (such as the standalone connectors, #639) would be skipped for one update.
# The hand-over reuses this source, channel and ref (nothing is resolved or fetched again) and
# happens at most once. An installer that does not know the hand-over (an older pinned ref) would
# resolve and fetch again, so this one carries on instead: one that does not name it is never run
# (a very old one may not know --print-ref either), and one that does must say, with --print-ref,
# that it would install exactly what it is handed.
NEXT="$SRC/scripts/install.sh"
takes_hand_over() {
  grep -q 'PPMA_HANDOVER_SRC' "$NEXT" || return 1
  would="$(PPMA_HANDED_OVER=1 PPMA_HANDOVER_SRC="$SRC" PPMA_HANDOVER_CHANNEL="$CHANNEL" \
    PPMA_HANDOVER_REF="$REF" sh "$NEXT" --print-ref 2>/dev/null)" || return 1
  [ "$would" = "$CHANNEL $REF" ]
}
if [ -z "$HANDED_OVER" ] && [ -f "$NEXT" ] && ! { [ -f "$0" ] && cmp -s "$0" "$NEXT"; } &&
  takes_hand_over; then
  say "Handing over to the installer of the version being installed"
  status=0
  PPMA_HANDED_OVER=1 PPMA_HANDOVER_SRC="$SRC" PPMA_HANDOVER_CHANNEL="$CHANNEL" \
    PPMA_HANDOVER_REF="$REF" sh "$NEXT" "$@" || status=$?
  exit "$status"
fi
[ -f "$SRC/desktop/main.js" ] || die "$SRC has no desktop/ shell (is PPMA_REF older than the desktop app?)"

need curl
need unzip

# `--retry` retries a timeout, not a dropped stream (CURLE_RECV_ERROR, the `SSL_read: unexpected
# eof` that cost the Weekly its `release.json` on 2026-10-29, #1922). `--retry-all-errors` covers
# that, but only curl >= 7.71 knows the flag and the macOS an end user installs on can be older,
# so it is added only where the local curl accepts it. `--version` parses the options and then
# exits without a transfer, which makes it the capability probe. Unquoted on purpose, so an empty
# value expands to no argument at all rather than an empty (URL-shaped) one.
RETRY_ALL=''
if curl --retry-all-errors --version >/dev/null 2>&1; then
  RETRY_ALL=--retry-all-errors
fi

# ------------------------------------------------------------------ 2. uv

# The PATH this shell started with. uv is set up here without touching shell startup files, so
# whether a new terminal finds `ppma` depends on this PATH, not the one this script adjusts (#344).
PATH_AT_START="$PATH"

# After the hand-over, so the installer being installed owns its prerequisites too (#659).
if ! command -v uv >/dev/null 2>&1; then
  if [ -x "$HOME/.local/bin/uv" ]; then
    PATH="$HOME/.local/bin:$PATH"
  else
    say "Installing uv (Python package manager)"
    # #1922: download first (a stalled or refused fetch is this script's error, not a piped
    # installer's silent no-op), with the same stall bound and dropped-stream retry as the desktop
    # runtime download.
    curl $RETRY_ALL -LsSf --connect-timeout 15 --max-time 120 --retry 3 --retry-delay 2 \
      --speed-limit 1024 --speed-time 30 https://astral.sh/uv/install.sh \
      -o "$WORK/uv-install.sh" ||
      die "installing uv failed (a stalled or refused download; see the curl error above)"
    env UV_NO_MODIFY_PATH=1 sh "$WORK/uv-install.sh" >/dev/null ||
      die "the uv installer failed"
    PATH="$HOME/.local/bin:$PATH"
  fi
fi
command -v uv >/dev/null 2>&1 || die "uv could not be installed"

# ------------------------------------------------------------------ 3. ppma

# What exactly is installed: its commit (ADR-0021 Amendment 4) and its build version
# (Amendment 14): from git for a checkout with history (PPMA_SOURCE), else from the compare API
# for this shallow clone's commit, else the pyproject.toml floor marked +unknown.
COMMIT="$(git -C "$SRC" rev-parse HEAD 2>/dev/null || true)"
FLOOR="$(awk '
  /^[[:space:]]*\[project\][[:space:]]*(#.*)?$/ { in_project = 1; next }
  /^[[:space:]]*\[/ { in_project = 0 }
  in_project && /^[[:space:]]*version[[:space:]]*=/ {
    line = $0
    sub(/^[^"]*"/, "", line)
    sub(/".*$/, "", line)
    print line
    exit
  }
' "$SRC/pyproject.toml")"
VERSION=""
if [ -f "$SRC/src/ppma/common/version.py" ]; then
  VERSION="$(uv run --no-project --quiet --python 3.12 python -I "$SRC/src/ppma/common/version.py" \
    --source "$SRC" --repo "$REPO" ${COMMIT:+--commit "$COMMIT"} ${REF:+--ref "$REF"} 2>/dev/null || true)"
fi
case "$VERSION" in
  "" | *+unknown)
    # A ppma-vX.Y.Z install is that version without asking anyone (Amendment 13 point 5), and a
    # tag older than version.py has no module to run: the current stable is one (#1559 F1).
    TAG_VERSION="$(printf '%s' "${REF:-}" |
      sed -n 's/^ppma-v\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)$/\1/p')"
    if [ -n "$TAG_VERSION" ]; then
      VERSION="$TAG_VERSION"
    else
      [ -n "$VERSION" ] || VERSION="${FLOOR:-0.0.0}+unknown"
      warn "couldn't read $REPO's history for this source: recording $VERSION, the pyproject.toml floor. Run 'gh auth login' or set GH_TOKEN to get the exact build version."
    fi
    ;;
esac

# Quit the running app first: it stops its sidecar, which must not keep serving from the tool
# environment `uv tool install --force` is about to replace (also when the tray started this).
quit_app() {
  if [ "$PLATFORM" = darwin ]; then
    osascript -e 'quit app "PPMA"' >/dev/null 2>&1 || true
    pattern="$APP_DIR/Contents/MacOS/"
  else
    pkill -TERM -f "$APP_DIR/electron" 2>/dev/null || true
    pattern="$APP_DIR/electron"
  fi
  # The app waits up to 8 s for its sidecar to stop (#495); give it a little more.
  i=0
  while pgrep -f "$pattern" >/dev/null 2>&1 && [ "$i" -lt 12 ]; do
    sleep 1
    i=$((i + 1))
  done
}
quit_app

say "Installing the ppma command"
# Install from wheels, not the source tree: the bridge is a path source outside the workspace
# (apps pin their own contract release), and uv installs path sources editable, which would
# point the installed command into $SRC, deleted when this script exits. The local packages are
# named as files, so a same-named package on an index can never stand in for them.
for pkg in "$SRC" "$SRC/contracts" "$SRC/bridge"; do
  uv build --quiet --wheel --python 3.12 --out-dir "$WORK/wheels" "$pkg"
done
uv tool install --force --quiet --python 3.12 --with "keyring>=25.0" \
  --with "$WORK"/wheels/ppma_contracts-*.whl --with "$WORK"/wheels/ppma_bridge-*.whl \
  "$WORK"/wheels/ppma-[0-9]*.whl
PPMA_BIN="$(uv tool dir --bin)/ppma"
[ -x "$PPMA_BIN" ] || die "ppma was not installed where expected ($PPMA_BIN)"
# uv is installed without modifying shell startup files. The desktop finds ppma by absolute path,
# but say how to use the command in a new terminal (#344). Ask the PATH the shell started with: the
# one above has just gained uv's bin directory, where ppma usually lands.
case ":$PATH_AT_START:" in
  *:"$(dirname "$PPMA_BIN")":*) ;;
  *) warn "To run 'ppma' from a new terminal, add $(dirname "$PPMA_BIN") to your PATH (or run 'uv tool update-shell')." ;;
esac

# Connectors are offered, not installed (#543): their wheels go into the tool environment, and the
# owner adds one from Configure app, which installs it in the bridge. Core ppma depends on none.
OFFER="$(uv tool dir)/ppma/share/ppma/connectors"
rm -rf "$OFFER"
mkdir -p "$OFFER"
for pyproject in "$SRC"/connectors/*/pyproject.toml; do
  [ -f "$pyproject" ] || continue
  grep -q '^\[project.entry-points."ppma.connectors"\]' "$pyproject" || continue
  uv build --quiet --wheel --python 3.12 --out-dir "$OFFER" "$(dirname "$pyproject")"
done
# What was installed, for the bridge (#543): it downloads connectors from a release only when this
# install is exactly that release's tag; a rolling or source install offers its shipped wheels only.
"$(uv tool dir)/ppma/bin/python" - "$OFFER/../install.json" "$CHANNEL" "$REF" "$VERSION" "$COMMIT" <<'RECORD'
import json
import sys

path, channel, ref, version, commit = sys.argv[1:]
record = {"channel": channel, "ref": ref or None, "version": version or None, "commit": commit or None}
with open(path, "w", encoding="utf-8") as out:
    json.dump(record, out, indent=2)
    out.write("\n")
RECORD

# Standalone connectors (#627, ADR-0037): asked for with PPMA_CONNECTORS, or already installed
# (then upgraded with ppma, so they keep speaking its SDK). Each is its own tool; ppma needs none.
if [ -f "$SRC/scripts/install-connectors.sh" ]; then
  sh "$SRC/scripts/install-connectors.sh" "$SRC" "$WORK/wheels" ||
    warn "standalone connectors were not installed; PPMA itself is"
fi

# ------------------------------------------------------------------ 4. desktop app

ZIP="electron-v$ELECTRON_VERSION-$PLATFORM-$EARCH.zip"
BASE="https://github.com/electron/electron/releases/download/v$ELECTRON_VERSION"
mkdir -p "$CACHE_DIR"
if [ ! -f "$CACHE_DIR/$ZIP" ]; then
  say "Downloading the desktop runtime (Electron $ELECTRON_VERSION)"
  # #1922: bound the wait, not the throughput. --speed-limit/--speed-time abort a transfer that
  # has stopped making progress (a stalled TLS stream) within 30 s, while a slow link that keeps
  # moving still gets the whole window; $RETRY_ALL keeps a dropped stream retryable.
  curl $RETRY_ALL -fL --progress-bar --connect-timeout 15 --retry 3 --retry-delay 2 \
    --speed-limit 1024 --speed-time 30 "$BASE/$ZIP" -o "$WORK/$ZIP" ||
    die "downloading the desktop runtime failed (a stalled or refused download)"
  curl $RETRY_ALL -fsSL --connect-timeout 15 --retry 3 --retry-delay 2 \
    --speed-limit 1024 --speed-time 30 "$BASE/SHASUMS256.txt" -o "$WORK/SHASUMS256.txt" ||
    die "fetching Electron's checksum list failed (a stalled or refused download)"
  expected="$(grep " \*\{0,1\}$ZIP\$" "$WORK/SHASUMS256.txt" | cut -d' ' -f1)"
  if command -v shasum >/dev/null 2>&1; then
    actual="$(shasum -a 256 "$WORK/$ZIP" | cut -d' ' -f1)"
  else
    actual="$(sha256sum "$WORK/$ZIP" | cut -d' ' -f1)"
  fi
  [ -n "$expected" ] && [ "$expected" = "$actual" ] || die "checksum mismatch for $ZIP"
  mv "$WORK/$ZIP" "$CACHE_DIR/$ZIP"
fi

say "Installing the PPMA app"
rm -rf "$WORK/electron"
unzip -q "$CACHE_DIR/$ZIP" -d "$WORK/electron"

copy_shell() { # $1 = resources dir
  rm -rf "$1/app" "$1/default_app.asar"
  mkdir -p "$1/app"
  # Every module by glob, not by name: an installer from before the hand-over (#659) still runs
  # its own steps on an update, and must still copy a module the fetched main.js requires (and a
  # pinned older ref lacks the newer ones).
  cp "$SRC/desktop/package.json" "$SRC/desktop"/*.js "$SRC/desktop"/trayTemplate*.png "$SRC/desktop/icon.png" "$1/app/"
  # The installer itself, so the app can update within its channel (tray -> Update PPMA).
  if [ -f "$SRC/scripts/install.sh" ]; then cp "$SRC/scripts/install.sh" "$1/app/install.sh"; fi
}

if [ "$PLATFORM" = darwin ]; then
  mkdir -p "$HOME/Applications"
  rm -rf "$APP_DIR"
  mv "$WORK/electron/Electron.app" "$APP_DIR"
  RES="$APP_DIR/Contents/Resources"
  copy_shell "$RES"
  # Name, bundle id and icon, so the Dock, menu bar and Finder say PPMA.
  PLIST="$APP_DIR/Contents/Info.plist"
  /usr/libexec/PlistBuddy -c "Set :CFBundleName PPMA" "$PLIST"
  /usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName PPMA" "$PLIST" 2>/dev/null ||
    /usr/libexec/PlistBuddy -c "Add :CFBundleDisplayName string PPMA" "$PLIST"
  /usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier $BUNDLE_ID" "$PLIST"
  ICONSET="$WORK/ppma.iconset"
  mkdir -p "$ICONSET"
  for s in 16 32 128 256 512; do
    sips -z "$s" "$s" "$SRC/desktop/icon.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
    d=$((s * 2))
    sips -z "$d" "$d" "$SRC/desktop/icon.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
  done
  iconutil -c icns "$ICONSET" -o "$RES/electron.icns"
  # The bundle changed, so re-seal it with an ad-hoc signature (not notarized: #284 step 2).
  codesign --force --deep --sign - "$APP_DIR" >/dev/null 2>&1 || warn "ad-hoc signing failed; macOS may refuse to open PPMA"
  xattr -dr com.apple.quarantine "$APP_DIR" 2>/dev/null || true
  touch "$APP_DIR"
else
  rm -rf "$APP_DIR"
  mkdir -p "$(dirname "$APP_DIR")"
  mv "$WORK/electron" "$APP_DIR"
  copy_shell "$APP_DIR/resources"
  cp "$SRC/desktop/icon.png" "$APP_DIR/ppma.png"
  mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications"
  cat >"$HOME/.local/bin/ppma-app" <<EOF
#!/bin/sh
exec "$APP_DIR/electron" "\$@"
EOF
  chmod +x "$HOME/.local/bin/ppma-app"
  cat >"$HOME/.local/share/applications/ppma.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=PPMA
Comment=Persistent Proactive Management Agent
Exec=$HOME/.local/bin/ppma-app
Icon=$APP_DIR/ppma.png
Categories=Office;Utility;
StartupWMClass=PPMA
EOF
fi

# ------------------------------------------------------------------ 5. config + open

mkdir -p "$CONFIG_DIR"
chmod 700 "$CONFIG_DIR"
# The app runs PPMA's default path: everything it learns is kept in ~/.local/share/ppma
# (ADR-0031). The installed sidecar always starts the hot-swappable configured
# engine. Model choice belongs to /app/ Settings, not to a pinned desktop agent.
# An upgrade preserves port/auth; legacy installer-pinned agents are migrated.
AUTH="strict"
AGENT="configured"
# The directory `claude` lives in, recorded so the app finds it when opened from Finder or a menu
# (which get a minimal PATH): nvm, npm prefixes and the like are only on the shell's PATH.
CLAUDE_DIR=""
if command -v claude >/dev/null 2>&1; then
  CLAUDE_DIR="$(dirname "$(command -v claude)")"
elif [ -x "$HOME/.local/bin/claude" ]; then
  CLAUDE_DIR="$HOME/.local/bin"
fi
if [ -f "$CONFIG_DIR/desktop.json" ]; then
  old_port="$(sed -n 's/.*"port": *\([0-9][0-9]*\).*/\1/p' "$CONFIG_DIR/desktop.json")"
  [ -z "${PPMA_PORT:-}" ] && [ -n "$old_port" ] && PORT="$old_port"
  old_auth="$(sed -n 's/.*"auth": *"\([a-z]*\)".*/\1/p' "$CONFIG_DIR/desktop.json")"
  # A config written before "auth" existed ran its sidecar on dev auth; keep that on upgrade.
  if [ -n "$old_auth" ]; then AUTH="$old_auth"; else AUTH="dev"; fi
fi
# Merge into desktop.json with the Python ppma was just installed with: settings the app wrote
# (backup_dir, agent_trust, ...) survive an upgrade, which the app itself now starts.
PPMA_PY="$(uv tool dir)/ppma/bin/python"
[ -x "$PPMA_PY" ] || die "ppma's Python was not installed where expected ($PPMA_PY)"
"$PPMA_PY" - "$CONFIG_DIR/desktop.json" "$PPMA_BIN" "$PORT" "$AUTH" "$AGENT" "$CLAUDE_DIR" \
  "$CHANNEL" "$REF" "$COMMIT" "$VERSION" "${PPMA_SOURCE:+$SRC}" <<'PY'
import json, os, sys
from datetime import datetime, timezone

path, ppma, port, auth, agent, claude_dir, channel, ref, commit, version, source = sys.argv[1:]
try:
    with open(path, encoding="utf-8") as handle:
        config = json.load(handle)
except (OSError, ValueError):
    config = {}
if not isinstance(config, dict):
    config = {}
config.update({"ppma": ppma, "port": int(port), "auth": auth, "agent": agent})
if claude_dir:
    config["path"] = claude_dir
config["install"] = {
    "channel": channel,
    "ref": ref or None,
    "commit": commit or None,
    "version": version or None,
    "source": source or None,
    "installed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
}
temporary = f"{path}.{os.getpid()}.tmp"
with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
    json.dump(config, handle, indent=2)
    handle.write("\n")
os.replace(temporary, path)
PY

case "$CHANNEL" in
  source) INSTALLED="from $SRC" ;;
  *) INSTALLED="$REF (channel: $CHANNEL)" ;;
esac
say "PPMA $VERSION is installed: $INSTALLED${COMMIT:+, commit $(printf '%.12s' "$COMMIT")} (data: ~/.local/share/ppma)."
if [ "$PLATFORM" = darwin ]; then
  echo "    Open it from ~/Applications/PPMA.app (or Spotlight: PPMA)."
else
  echo "    Open it from your app menu, or run: ppma-app"
fi
echo "    Uninstall (keeps your data):"
echo "      gh api repos/$REPO/contents/scripts/install.sh -H 'Accept: application/vnd.github.raw' | sh -s -- --uninstall"

if [ -z "${PPMA_NO_OPEN:-}" ]; then
  if [ "$PLATFORM" = darwin ]; then
    open "$APP_DIR"
  elif [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    nohup "$HOME/.local/bin/ppma-app" >/dev/null 2>&1 &
  fi
fi
