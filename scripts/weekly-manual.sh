#!/usr/bin/env bash
# One-command local, exact-SHA manual rehearsal (#1893). No tags are written here.
set -euo pipefail

usage() {
  echo "Usage: bash scripts/weekly-manual.sh FULL_MAIN_SHA [--full] [--overrule] [--publish]" >&2
  exit 2
}

(( $# >= 1 )) || usage
sha="$1"
shift
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || usage
full=false
overrule=false
publish=false
for flag in "$@"; do
  case "$flag" in
    --full) full=true ;;
    --overrule) overrule=true ;;
    --publish) publish=true ;;
    *) usage ;;
  esac
done
command -v gh >/dev/null || { echo "gh CLI is required" >&2; exit 2; }
command -v git >/dev/null || { echo "git is required" >&2; exit 2; }
command -v uv >/dev/null || { echo "uv is required" >&2; exit 2; }
command -v make >/dev/null || { echo "make is required" >&2; exit 2; }

# The receipt names who ran it: a receipt without an operator cannot be
# corroborated against the Issue comment the owner later attests (#1893).
operator="$(gh api user --jq .login 2>/dev/null || true)"
[[ -n "$operator" ]] || { echo "Cannot verify GitHub login" >&2; exit 2; }

# The trusted writer accepts only owner-authored comments. A tester may still
# rehearse locally and give the resulting receipt to the owner, but must not
# publish a comment that the attestation workflow is guaranteed to reject.
if "$publish"; then
  if [[ "$operator" != "Jianyu010" ]]; then
    echo "Only owner Jianyu010 may publish attestation evidence; retaining local receipt instead." >&2
    publish=false
  fi
fi

# Leave the directory and receipt for human inspection; do not delete local evidence.
work="$(mktemp -d "${TMPDIR:-/tmp}/ppma-weekly-manual.XXXXXX")"
source_dir="$work/PPMA"
printf 'Manual run workspace: %s\n' "$work"
gh repo clone Jianyu010/PPMA "$source_dir" -- --filter=blob:none --no-checkout
# Verify main ancestry *before* running any candidate code in the operator's
# environment. Fetch complete history: a depth-1 candidate can hide ancestry.
git -C "$source_dir" fetch --no-tags origin "$sha"
git -C "$source_dir" fetch --no-tags origin main:refs/remotes/origin/main
if ! git -C "$source_dir" merge-base --is-ancestor "$sha" refs/remotes/origin/main; then
  echo "Candidate SHA is not on main; refusing to execute unapproved code." >&2
  exit 2
fi
git -C "$source_dir" checkout --detach "$sha"
actual="$(git -C "$source_dir" rev-parse HEAD)"
[[ "$actual" == "$sha" ]] || { echo "SHA mismatch: abort" >&2; exit 2; }

# This runs in the user's trusted local environment (not PR CI). A --full run
# adds the current standalone soak and live targets; it is NOT the full Weekly
# scenario matrix and is never an automated-pass attestation.
set +e
(
  set -e
  cd "$source_dir" || exit 2
  uv sync --locked
  make check
  if "$full"; then
    make soak
    make live
  fi
)
exit_code=$?
set -e

outcome="FAIL"
if "$overrule"; then
  # Explicit human OVERRULE must never silently become PASS merely because
  # the limited local checks passed while the full Weekly is still red.
  outcome="OVERRULE"
elif (( exit_code == 0 )); then
  outcome="PASS"
fi
mode="make check"
if "$full"; then
  mode="make check + make soak + make live (not full Weekly scenario matrix)"
fi
stamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
receipt="$work/manual-weekly-receipt.md"
{
  printf 'MANUAL_WEEKLY_RUN\n'
  printf 'Candidate SHA: %s\n' "$sha"
  printf 'Outcome: %s\n' "$outcome"
  printf 'Run checks: %s\n' "$mode"
  printf 'Exit code: %s\n' "$exit_code"
  printf 'UTC: %s\n' "$stamp"
  printf 'Operator: %s\n' "$operator"
  # Evidence is the local workspace and the commands above; nothing is uploaded
  # and no transcript, key or user data enters the receipt.
  printf 'Evidence: local workspace %s (never uploaded)\n' "$work"
  printf 'Provenance: HUMAN-ATTESTED ONLY; NOT AUTOMATED WEEKLY PASS\n'
} > "$receipt"
printf '\nManual receipt (no model transcripts): %s\n' "$receipt"
if "$publish"; then
  gh issue comment 1893 --repo Jianyu010/PPMA --body-file "$receipt"
  echo "Use this new comment URL in Actions > Weekly manual rollback (attested)."
else
  echo "Post this receipt as a comment on https://github.com/Jianyu010/PPMA/issues/1893."
fi
if (( exit_code != 0 )); then
  echo "Local checks failed (exit $exit_code); manual outcome is $outcome." >&2
fi
echo "Neither this script nor its receipt changes a Git tag or a release gate."
if [[ "$outcome" == "FAIL" ]]; then
  exit 2
fi
