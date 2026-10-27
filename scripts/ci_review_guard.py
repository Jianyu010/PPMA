"""Admit the OpenCode review only for a head whose static check already passed (#805, #1529).

Tier 1's ``check`` job (``make lint``, ``make types``, ``make arch`` and the rest of ``ci.yml``)
used to run beside OpenCode Review, so a PR whose Ruff or mypy step had already failed still spent
the shared gateway's model calls. #808, the P0 of #805, made ``check`` stop at its first failing
step; this is the cross-workflow half. ``opencode-review.yml`` fetches this file and
``ci_gate.py`` from the contents API at ``github.workflow_sha`` — the commit that holds the
workflow, never the PR's — runs them from a directory of its own, and starts the review only when
this script says ``admit=true``.

Read-only: it posts no status, comment or review, so a refusal can never be read as a passed
review. The gate keeps its own rules: a skipped review is not a review, so ``merge-gate`` stays
pending until a review of that exact head exists.

A decision (exit 0, ``admit=false``) refuses a closed PR or a draft, a head the event no longer
describes, a retargeted base, a ``check`` that has not concluded ``success`` on the head (missing,
queued, running, failed, cancelled, skipped), another open PR sharing the head, a newer review run
for the same head, and a manual dispatch that did not come from the default branch.

Not being able to decide (exit 1, ``admit=false``, ``::error::``) covers incomplete data — no
readable head or base — and any API failure. It fails closed and visibly: the sweep re-runs a
review run that ended without a review, and only once that head's ``check`` passed (#1529).

Residual limitation, accepted in #1529: ``check`` can still turn red *after* this preflight read
it green — a re-run, or a step later in the same ``check`` run — so a model call can overlap a
failure that started afterwards. Only a second guard immediately before each paid batch would
close that.

Environment: ``GITHUB_TOKEN``, ``GITHUB_REPOSITORY``, ``GITHUB_RUN_ID``, ``GITHUB_API_URL``.
Event values arrive only through env, never through ``${{ }}`` in the workflow's ``run:``;
everything else comes from the API.
"""

from __future__ import annotations

import argparse
import http.client
import os
import re
import sys

from scripts.ci_gate import STATIC_CHECK, GitHub, tier1_problems

SHA = re.compile(r"[0-9a-f]{40}")


class Incomplete(Exception):
    """GitHub answered, but not with enough of a PR to decide on it: never admit on a guess."""


def dispatch_problems(event: str, ref: str, default_branch: str) -> list[str]:
    """Why a manual dispatch may not review (empty when it may).

    A dispatch runs the workflow file of the ref it was dispatched from, so one from a PR branch
    runs that branch's copy. Only a dispatch from the default branch is admitted: it is the one
    whose file main holds, and this check runs inside it.
    """
    if event != "workflow_dispatch":
        return []
    if not default_branch:
        raise Incomplete("the repository's default branch is unreadable")
    if ref != f"refs/heads/{default_branch}":
        return [f"a manual dispatch must come from `{default_branch}`, not `{ref or 'nothing'}`"]
    return []


def admission_problems(
    gh: GitHub,
    number: int,
    *,
    event: str,
    event_sha: str = "",
    event_base: str = "",
    run_id: int = 0,
) -> list[str]:
    """Why this run must not review the PR's head (empty when it may).

    The PR is read fresh rather than trusted from the event: a synchronize or an edit that lands
    between the event and this step would otherwise spend a review on a head or base the reviewer
    is no longer meant to judge. ``run_id`` is this run's own id, so a re-run attempt of it does
    not stand down for itself.
    """
    pull = gh.pull(number, wait=False)
    if not isinstance(pull, dict) or not pull:
        raise Incomplete(f"GitHub returned no pull request for #{number}")
    head = str((pull.get("head") or {}).get("sha") or "")
    if not SHA.fullmatch(head):
        raise Incomplete(f"PR #{number} has no readable head commit")
    base = str((pull.get("base") or {}).get("ref") or "")
    if not base:
        raise Incomplete(f"PR #{number} has no readable base branch")
    state = pull.get("state", "open")
    if state != "open":
        return [f"the PR is {state}"]
    if event != "workflow_dispatch" and not SHA.fullmatch(event_sha):
        raise Incomplete("the event carries no readable head commit")
    if event_sha and event_sha != head:
        return [f"the PR's head moved past this event (now {head[:7]})"]
    if event_base and event_base != base:
        return [f"the PR's base moved from `{event_base}` to `{base}` since this event"]
    if pull.get("draft"):
        return ["the PR is a draft"]
    # The same read ``merge-gate`` makes, so a review and the gate never disagree about tier 1.
    unchecked = tier1_problems(gh.check_runs(head), [STATIC_CHECK])
    if unchecked:
        return [f"`{STATIC_CHECK}` did not pass on this commit: {unchecked[0]}"]
    others = [n for n in gh.open_pulls_with_head(head) if n != number]
    if others:
        return [f"another open PR (#{others[0]}) has this head"]
    # A newer run for the same head reviews it itself, or refuses it for a reason this run would
    # find too. Either way this one would double the gateway's cost for nothing. A cancelled run
    # was stopped deliberately, and a skipped one (another label, a draft) never reviewed anything,
    # so neither stands in for the review.
    newer = [
        int(run["id"])
        for run in gh.review_runs(head)
        if run.get("id") is not None
        and int(run["id"]) > run_id
        and run.get("conclusion") not in ("cancelled", "skipped")
    ]
    if newer:
        return [f"a newer review run ({max(newer)}) covers this head"]
    return []


def _output(name: str, value: str) -> None:
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"{name}={value}\n")
    print(f"{name}={value}")


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``opencode-review.yml``: admit the review, or refuse and say why."""
    parser = argparse.ArgumentParser(prog="ci_review_guard", description="review preflight")
    parser.add_argument("--pr", type=int, required=True, help="pull request to review")
    args = parser.parse_args(argv)
    event = os.environ.get("EVENT", "")
    try:
        gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
        refusals = dispatch_problems(
            event, os.environ.get("REF", ""), os.environ.get("DEFAULT_BRANCH", "")
        )
        if not refusals:
            refusals = admission_problems(
                gh,
                args.pr,
                event=event,
                event_sha=os.environ.get("EVENT_SHA", ""),
                event_base=os.environ.get("EVENT_BASE", ""),
                run_id=int(os.environ.get("GITHUB_RUN_ID") or 0),
            )
    except (
        Incomplete,
        OSError,  # urllib.error.URLError and a timeout
        ValueError,  # a body that is not JSON, or not the shape read below
        KeyError,
        http.client.HTTPException,  # a truncated or reset body
    ) as exc:
        _output("admit", "false")
        print(f"::error::review preflight could not decide, so no review starts: {exc}")
        return 1
    _output("admit", "false" if refusals else "true")
    if refusals:
        print(f"::notice::review preflight refused this head: {refusals[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
