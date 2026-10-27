#!/bin/sh
# Standalone connectors (#627, ADR-0037): install.sh runs this after it installed the ppma command.
#
#   sh scripts/install-connectors.sh <source tree> <dir holding the ppma_contracts and ppma_bridge wheels>
#
# A standalone connector (eventkit, code, obsidian, anki) is an App SDK app that runs as its own
# process, not in the bridge (gcal and gmail are offered to the bridge instead, #543). Its
# pyproject.toml says
#   [tool.ppma-connector]
#   kind = "standalone"
# Each one is its own `uv tool` (own environment, own `ppma-<name>` command); core ppma depends on
# none of them. For every standalone connector in the source tree:
#   - asked for (PPMA_CONNECTORS="eventkit code", spaces or commas) or already installed: it is
#     (re)installed from this tree, against the same contracts and bridge wheels as ppma;
#   - newly installed: `ppma-<name> --login on` (macOS) starts it now and at every login; a
#     connector that cannot start yet (code with no repositories) says what to run;
#   - upgraded: `ppma-<name> --login refresh` restarts it on the new code if it starts at login.
# A connector whose pyproject says `login = "saved"` (obsidian) starts at login only on the command
# the owner saved with `--login on`, so a first install says how and an upgrade refreshes it;
# `login = "manual"` (anki) has no login item at all and is only told how to run.
# A connector's data and its link live in its own data directory, outside the tool environment,
# so an upgrade keeps them. A failing connector warns and never fails the PPMA install.
#
# `install.sh --uninstall` stops each installed connector (`--login off`) and removes its tool.
#
# Environment: PPMA_CONNECTORS (names to add), PPMA_CONNECTOR_PLATFORM (darwin or linux; default
# from uname, for tests).

set -eu

say() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }

case "${PPMA_CONNECTOR_PLATFORM:-$(uname -s)}" in
  darwin | Darwin) PLATFORM=darwin ;;
  *) PLATFORM=other ;;
esac
BIN="$(uv tool dir --bin)"
TOOLS="$(uv tool list 2>/dev/null || true)"

# The uv tool names of installed connectors, one per line.
installed_tools() { printf '%s\n' "$TOOLS" | sed -n 's/^\(ppma-connector-[a-z0-9-]*\) v.*/\1/p'; }

SRC="$1"
WHEELS="$2"
REQUESTED=" $(printf '%s' "${PPMA_CONNECTORS:-}" | tr ',' ' ') "
FOUND=" "
ADDABLE=""

# $1 = connector directory, $2 = 1 when it is installed already
install_one() {
  dir="$1"
  name="$(basename "$dir")"
  dist="$(sed -n 's/^name *= *"\([^"]*\)".*/\1/p' "$dir/pyproject.toml" | head -n 1)"
  out="$(mktemp -d)"
  uv build --quiet --wheel --python 3.12 --out-dir "$out" "$dir" || return 1
  uv tool install --force --quiet --python 3.12 \
    --with "$WHEELS"/ppma_contracts-*.whl --with "$WHEELS"/ppma_bridge-*.whl \
    "$out"/*.whl || return 1
  rm -rf "$out"
  login_mode="$(sed -n 's/^login *= *"\([a-z]*\)".*/\1/p' "$dir/pyproject.toml" | head -n 1)"
  [ -n "$login_mode" ] || login_mode=auto
  if [ "$PLATFORM" != darwin ]; then
    if [ "$name" = obsidian ]; then
      echo "    Run it with: ppma-obsidian --vault PATH (add --allow-writes only when wanted)"
    elif [ "$name" = anki ]; then
      echo "    Run it with: ppma-anki --deck NAME --check (add --allow-writes only when wanted)"
    else
      echo "    Run it with: ppma-$name (starting at login is built for macOS only)"
    fi
    return 0
  fi
  if [ "$login_mode" = manual ]; then
    if [ "$name" = anki ]; then
      echo "    Run it with: ppma-anki --deck NAME --check (add --allow-writes only when wanted)"
    else
      echo "    Run it with: ppma-$name"
    fi
    return 0
  fi
  if [ "$login_mode" = saved ]; then
    # Its start needs the owner's explicit choices (Obsidian: the vaults), so a first install only
    # says how; once turned on with --login on, an upgrade restarts the command the owner saved.
    if [ "$2" = 1 ]; then
      "$BIN/ppma-$name" --login refresh || warn "could not restart the $name connector"
    elif [ "$name" = obsidian ]; then
      echo "    Run it with: ppma-obsidian --vault PATH --login on (add --allow-writes only when wanted)"
    else
      echo "    Run it with: ppma-$name ... --login on"
    fi
    return 0
  fi
  if [ "$2" = 1 ]; then
    "$BIN/ppma-$name" --login refresh || warn "could not restart the $name connector"
  else
    "$BIN/ppma-$name" --login on ||
      warn "the $name connector is installed but not started; see connectors/$name/README.md"
  fi
}

for pyproject in "$SRC"/connectors/*/pyproject.toml; do
  [ -f "$pyproject" ] || continue
  grep -q '^kind = "standalone"' "$pyproject" || continue
  dir="$(dirname "$pyproject")"
  name="$(basename "$dir")"
  FOUND="$FOUND$name "
  dist="$(sed -n 's/^name *= *"\([^"]*\)".*/\1/p' "$pyproject" | head -n 1)"
  present=0
  installed_tools | grep -qx "$dist" && present=1
  case "$REQUESTED" in *" $name "*) wanted=1 ;; *) wanted=0 ;; esac
  if [ "$present" = 0 ] && [ "$wanted" = 0 ]; then
    ADDABLE="$ADDABLE $name"
    continue
  fi
  if [ "$present" = 1 ]; then say "Upgrading the $name connector"; else say "Installing the $name connector"; fi
  install_one "$dir" "$present" || warn "the $name connector could not be installed"
done

for name in $REQUESTED; do
  case "$FOUND" in *" $name "*) ;; *) warn "no standalone connector named '$name' (have:$FOUND)" ;; esac
done
if [ -n "$ADDABLE" ]; then
  echo "    Connectors you can add:$ADDABLE (re-run with PPMA_CONNECTORS=\"<names>\")"
fi
