"""The merger: merge every PR with a green ``merge-gate``, oldest first (ADR-0021 Amendment 5).

Runs as the ``merge`` job of ``.github/workflows/gate-queue.yml`` (main's code, a ``ppma-gate``
runner) after every gate event, on the 15-minute sweep and on a dispatch, from the sparse checkout's
root: ``python3 -m scripts.ci_merge [--dry-run]``. Standard library only; the rules that decide
what counts as a green tier 1 come from ``scripts/ci_gate.py``.

``merge-gate`` judges a PR's own change, so ``main`` moving does not make it stale: a PR does not
have to be up to date with ``main`` to merge, and the merger never updates a branch. A textual
conflict blocks itself (GitHub refuses the merge); a semantic one (each PR passes alone, the two
together do not) can break ``main``, which the nightly's tier 1 on ``main`` reports and which keeps
a broken ``main`` from being released (``release-contracts.yml`` runs ``make check`` first).

One run looks at every open PR into ``main``; the job's concurrency group keeps runs one at a time:

- a PR is **eligible** when it is not a draft, has no ``pr/hold`` label and does not conflict with
  its base; what it changes does not matter (CI, ADRs and the invariants too, ADR-0021
  Amendment 6);
- **merge**: every eligible PR whose head has a green ``merge-gate`` is merged with a merge commit,
  oldest first, each pinned to its head (a push in between fails that merge). A green gate counts
  only while every tier-1 check (``REQUIRED_CHECKS``) still passes on the head: a tier-1 run that
  starts again on a green head (a re-run, a hygiene re-check after an edit) no longer sets the gate
  pending (#500), so the merger reads the checks itself. A PR that an earlier merge of the same run
  put in conflict is refused by GitHub and skipped; the next run reports the conflict;
- **conflict**: a PR (not a draft, no ``pr/hold``) that conflicts with ``main`` runs no tier 1 at
  all (GitHub starts no ``pull_request`` workflow for it), so it gets one comment per head asking
  for ``main`` to be merged in, whatever its gate says;
- **pending**: a PR whose head reads a green ``merge-gate`` but which the merger will not take —
  a check running again, a stale relevance judgement, or a finding that arrived after the gate
  went green — gets ``merge-gate: pending`` with the reason. The gate cannot know those (#1670),
  and a green check next to a merger that skips the PR every run tells nobody why. The note is
  written only while the gate still reads green on the same head of an open PR into ``main``
  (re-read at the write, since a run visits several PRs) and only for a note's own sake: it is
  informational, so a failed read or write leaves the run alone instead of failing it;
- **unqueue**: the label ``merge-queue`` of the old one-at-a-time queue (#441) is removed.

The merger's own pending status is marked ``merger: …`` and is not read back as the gate's
verdict: only a gate run can restore ``merge-gate``, so treating its own write as the gate would
deadlock a PR that an answered finding (which wakes only the merger) has made mergeable again.
The statuses *history* is read for that reason — the combined status keeps only the latest one
per context, where the note would have replaced the gate's verdict — and the gate's own sweep
skips the note the same way (``ci_gate.GitHub.gate_description``), or it would never judge the
head again.

A merge with the workflow's token cannot change ``.github/workflows/`` (GitHub refuses it; the
refusal is commented once per head and a person merges), and starts no push workflow, so after
such a merge the merger dispatches ``release-contracts.yml`` when the PR touched ``contracts/``
(#443) and ``release-ppma.yml`` when it touched ``CHANGELOG.md`` (a stable release PR, #527); a
merge with the merge token (``PPMA_MERGE_TOKEN``, ``MERGE_WITH_TOKEN``) does both itself.

**The nightly throttle (#2067).** A red ``main`` should not keep taking features. One open issue
titled ``Nightly red streak (<n>)`` with label ``nightly/red`` (maintained by
``scripts/ci_nightly.py``) is the state: after ``THROTTLE_AFTER`` consecutive red *scheduled*
nights, or at once when the latest red night failed soak or live, the merger holds PRs labelled
``type/feature``, ``type/enhancement``, ``new feature`` or ``type/perf``. Bug fixes, docs, tests,
CI and ``priority/critical`` security fixes still merge. The owner releases one merge at a time by
adding ``pr/hold-override``: the merger checks who added it (the repository owner only) before a
merge, posts one audit comment naming the override and the streak, and removes the label once
merged. The state is re-read before each merge of a throttled PR, an API error reading it fails
open with a warning, and a malformed state fails closed for the throttle decision only.

``--dry-run`` reads everything and prints the steps it would take, writing nothing. ``plan`` is a
pure function of the PRs' facts, so the rules are tested without GitHub.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import urllib.error
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from scripts.ci_gate import (
    CONTEXT,
    HOLD,
    HOLD_NAMES,
    LABEL,
    MERGER_PENDING,
    OVERRIDE,
    STATUS_LIMIT,
    THROTTLE_AFTER,
    THROTTLE_LABEL,
    THROTTLE_TITLE,
    THROTTLED_LABELS,
    GitHub,
    codex_problems,
    review_finding_problems,
    review_problems,
    tier1_problems,
)

QUEUE = "merge-queue"
BASE = "main"
RELEASES = (("contracts/", "release-contracts.yml"), ("CHANGELOG.md", "release-ppma.yml"))
CONFLICT_MARK = "<!-- ci-merge:conflict sha={sha} -->"
REFUSED_MARK = "<!-- ci-merge:refused-{action} sha={sha} -->"
OVERRIDE_MARK = "<!-- ci-merge:override sha={sha} -->"
# #2067: readers of the state issue ci_nightly.py maintains (its STATE_MARK/STATE_STREAK pair).
THROTTLE_MARK = re.compile(r"<!-- ppma-nightly-state: run=\d+ streak=(\d+) hard=([01]) -->")
THROTTLE_STREAK = re.compile(r"^Nightly red streak \((\d+)\)$")


@dataclass(frozen=True)
class Throttle:
    """The nightly's red streak, as the merger reads it from the state issue (#2067).

    ``malformed`` is a state issue that exists but cannot be read: it fails closed for the
    throttle decision only, never for an ordinary gate. A failed *read* is different: ``throttle``
    returns an inactive state and the run warns, so a GitHub outage does not stop all work.
    """

    streak: int = 0
    hard: bool = False
    malformed: bool = False

    @property
    def active(self) -> bool:
        return self.malformed or self.hard or self.streak >= THROTTLE_AFTER

    def why(self) -> str:
        if self.malformed:
            return "the nightly red-streak state cannot be read (the throttle fails closed)"
        kind = " (soak/live failed)" if self.hard else ""
        return f"nightly red streak {self.streak}{kind}"


@dataclass(frozen=True)
class Pull:
    """The facts about one open PR that the queue decides on."""

    number: int
    sha: str
    labels: frozenset[str]
    draft: bool
    gate: str
    """``merge-gate`` on the head: success, pending, failure, error, or missing."""
    conflicts: bool = False
    refusal: str = ""
    """Why a green gate was downgraded (``""`` when the status itself is not success)."""
    hold: str = ""
    """Why the nightly throttle holds this PR (``""`` when it does not, #2067)."""
    override: str = ""
    """The owner login that released this PR with ``pr/hold-override`` (``""`` otherwise)."""

    def blocked(self) -> str | None:
        """Why the merger leaves this PR alone, or ``None`` when it is eligible."""
        if self.draft:
            return "draft"
        if HOLD_NAMES & self.labels:
            return f"`{HOLD}`"
        if self.conflicts:
            return "conflicts with main"
        if self.hold:
            return self.hold
        return None


@dataclass(frozen=True)
class Step:
    """One merger step: ``merge``, ``conflict``, ``pending``, ``throttled`` or ``unqueue``."""

    action: str
    number: int
    sha: str
    reason: str
    override: str = ""
    """The owner who released this merge with ``pr/hold-override`` (#2067)."""
    throttle: bool = False
    """Re-read the nightly state before this merge: it may have changed since ``facts``."""


def plan(pulls: list[Pull]) -> list[Step]:
    """The steps of one run, in order; see the module docstring."""
    ordered = sorted(pulls, key=lambda p: p.number)
    steps = [
        Step("unqueue", p.number, p.sha, "the one-at-a-time queue is gone")
        for p in ordered
        if QUEUE in p.labels
    ]
    for pull in ordered:
        if pull.refusal:
            steps.append(Step("pending", pull.number, pull.sha, pull.refusal))
    for pull in ordered:
        if pull.conflicts and not pull.draft and not HOLD_NAMES & pull.labels:
            steps.append(Step("conflict", pull.number, pull.sha, "conflicts with main"))
    for pull in ordered:
        if (
            pull.hold
            and pull.gate == "success"
            and not pull.draft
            and not HOLD_NAMES & pull.labels
            and not pull.conflicts
        ):
            steps.append(Step("throttled", pull.number, pull.sha, pull.hold))
    for pull in ordered:
        if pull.blocked() is None and pull.gate == "success":
            reason = f"`{CONTEXT}` green"
            if pull.override:
                reason += f"; `{OVERRIDE}` by @{pull.override}"
            steps.append(
                Step(
                    "merge",
                    pull.number,
                    pull.sha,
                    reason,
                    override=pull.override,
                    throttle=bool(THROTTLED_LABELS & pull.labels) and not pull.override,
                )
            )
    return steps


def throttle(gh: GitHub) -> Throttle:
    """The nightly red streak from its state issue; an API error fails open and warns (#2067)."""
    try:
        issues = gh.pages(
            f"/issues?state=open&labels={urllib.parse.quote(THROTTLE_LABEL)}&per_page=100"
        )
    except Exception as exc:
        print(
            f"::warning::could not read the nightly red-streak state; feature merges are not "
            f"throttled ({type(exc).__name__}: {str(exc)[:160]})"
        )
        return Throttle()
    states = [
        issue
        for issue in issues
        if "pull_request" not in issue and str(issue.get("title", "")).startswith(THROTTLE_TITLE)
    ]
    if not states:
        return Throttle()
    state = states[0]
    marker = THROTTLE_MARK.search(str(state.get("body") or ""))
    if marker:
        return Throttle(int(marker.group(1)), marker.group(2) == "1")
    title = THROTTLE_STREAK.match(str(state.get("title") or ""))
    if title:  # its body was edited without the marker; the title still carries the streak
        return Throttle(int(title.group(1)))
    return Throttle(malformed=True)


def override_actor(gh: GitHub, number: int) -> str:
    """The login that most recently added ``pr/hold-override`` to ``number`` (``""`` if none)."""
    actor = ""
    for event in gh.pages(f"/issues/{number}/events?per_page=100"):
        if event.get("event") == "labeled" and (event.get("label") or {}).get("name") == OVERRIDE:
            actor = str((event.get("actor") or {}).get("login") or "")
    return actor


def _throttled(gh: GitHub, number: int, labels: frozenset[str], state: Throttle) -> tuple[str, str]:
    """``(hold, override)`` for one PR under the nightly throttle (#2067)."""
    if not state.active or not THROTTLED_LABELS & labels:
        return "", ""
    if OVERRIDE in labels:
        owner = gh.repo.split("/")[0]
        actor = override_actor(gh, number)
        if actor and actor == owner:
            return "", actor
        who = f"@{actor}" if actor else "nobody recorded"
        return f"`{OVERRIDE}` is set by {who}, not the owner account", ""
    return state.why(), ""


def _statuses(gh: GitHub, sha: str) -> list[dict[str, Any]]:
    """Every ``merge-gate`` status on ``sha``.

    The history, not the combined status: that one keeps only the latest status per context, so
    the merger's own pending note (``merger: …``, #1670) would hide the gate's verdict and leave
    the PR unmergeable for good.
    """
    return [
        s
        for s in gh.call("GET", f"/commits/{sha}/statuses?per_page=100") or []
        if s.get("context") == CONTEXT
    ]


def _status_time(status: dict[str, Any]) -> str:
    return str(status.get("updated_at") or status.get("created_at") or "")


def _merger_posted(status: dict[str, Any]) -> bool:
    """Whether ``status`` is the merger's own pending, not the gate's verdict."""
    return str(status.get("description") or "").startswith(MERGER_PENDING)


def gate_state(gh: GitHub, sha: str) -> str:
    """``merge-gate``'s newest state on ``sha`` (``missing`` when it has none).

    The combined status lists one status per context, but the newest is picked by time anyway, so
    a stale ``success`` can never outrank a later ``pending`` or ``failure``.

    A pending the merger posted itself is skipped: it records why the merger is waiting, and only
    a gate run can restore the gate. Reading it back would deadlock the PR.
    """
    found = _statuses(gh, sha)
    if not found:
        return "missing"
    verdicts = [s for s in found if not _merger_posted(s)]
    newest = max(verdicts or found, key=_status_time)
    return str(newest.get("state") or "missing")


def _post_pending(gh: GitHub, sha: str, why: str, run_url: str) -> None:
    """Make a green head read ``merge-gate: pending`` while the merger refuses it (#1670).

    ``why`` is one of the merger's own findings, which the gate never sees. One status per
    distinct reason: the 15-minute sweep must not append one per run.
    """
    if gate_state(gh, sha) != "success":
        # The note explains why a head the gate still calls green is not merged. Once the
        # gate has gone to pending, failure or error its own verdict and reason are newer and
        # more important; overlaying them with the merger's note would hide the failure
        # (#1670 F2).
        return
    text = f"{MERGER_PENDING}{why}"[:STATUS_LIMIT]
    found = _statuses(gh, sha)
    newest = max(found, key=_status_time) if found else None
    if newest and newest.get("state") == "pending" and str(newest.get("description") or "") == text:
        return
    gh.status(sha, "pending", text, run_url)


def _stale_note(gh: GitHub, number: int, sha: str) -> str:
    """Why ``number``'s head may not be noted now (``""`` when it still may).

    ``facts`` and ``plan`` decide from a snapshot and one run visits several PRs, so these are
    read again at the write: a closed PR, a base other than ``main`` or a moved head would put
    the note on a commit that is no longer the head, or on a PR the gate does not apply to
    (#1670 F2/F5). ``_post_pending`` reads the gate itself; see it for why that one matters.
    """
    pull = gh.call("GET", f"/pulls/{number}") or {}
    if pull.get("state", "open") != "open":
        return "no longer open"
    if (pull.get("base") or {}).get("ref", BASE) != BASE:
        return f"its base is no longer `{BASE}`"
    if (pull.get("head") or {}).get("sha", sha) != sha:
        return "pushed since"
    return ""


def _pending(gh: GitHub, number: int, sha: str, why: str, run_url: str) -> None:
    """Note a refusal on ``sha``, unless it no longer holds or the write itself fails.

    The note tells people why a green PR is not merged: worth a read and a write, never the
    run's remaining merges. An expired token or a GitHub hiccup here must not skip every PR
    after this one, so a failure is printed and the run goes on (#1670 F3).
    """
    try:
        stale = _stale_note(gh, number, sha)
        if stale:
            print(f"pending: #{number} skipped ({stale})")
            return
        _post_pending(gh, sha, why, run_url)
    except Exception as exc:  # informational only: see the docstring
        print(f"pending: #{number} not noted ({type(exc).__name__}: {str(exc)[:180]})")


def still_mergeable(
    gh: GitHub,
    number: int,
    sha: str,
    *,
    required: list[str] | None = None,
    checks: GitHub | None = None,
) -> str | None:
    """Why a PR planned for merging may no longer merge (``None`` when it still may).

    One run merges several PRs, so the snapshot ``facts`` read can be old by the time a later
    PR's turn comes. Any of these since then stops that merge: a ``pr/hold`` or a draft conversion,
    a base other than ``main``, a new push, a gate that is no longer green, or a ``required`` tier-1
    check on the head that is running again or failed (read with ``checks``, as ``facts`` does).
    """
    pull = gh.call("GET", f"/pulls/{number}") or {}
    labels = {label.get("name") for label in pull.get("labels") or []}
    if pull.get("state", "open") != "open":
        return "no longer open"
    if (pull.get("base") or {}).get("ref", BASE) != BASE:
        return f"its base is no longer `{BASE}`"
    if pull.get("draft"):
        return "a draft now"
    if HOLD_NAMES & set(labels):
        return f"`{HOLD}` added"
    # Fail closed even when a green gate was posted before another merge or
    # linked Issue update; the final preflight reads current GitHub evidence.
    from scripts.ci_pr_relevance import relevance_problems

    stale = relevance_problems(gh, pull)
    if stale:
        return stale[0]
    if (pull.get("head") or {}).get("sha", sha) != sha:
        return "pushed since"
    gate = gate_state(gh, sha)
    if gate != "success":
        return f"`{CONTEXT}` is {gate} now"
    problems = tier1_problems((checks or gh).check_runs(sha), required) if required else []
    if problems:
        return problems[0]
    if required and LABEL not in labels:
        # A newer OpenCode review or reply may have arrived after the gate went green,
        # before its next sweep. The merger must not race past that finding.
        reviews = gh.reviews(number)
        review_issues = review_problems(
            sha, reviews, gh.review_runs(sha), gh.base_changed_at(number)
        )
        if review_issues:
            return review_issues[0]
        threads = gh.threads(number)
        findings = review_finding_problems(gh, pull, reviews, threads)
        findings += codex_problems(threads)
        if findings:
            return findings[0]
    return None


def facts(gh: GitHub, required: list[str], checks: GitHub | None = None) -> list[Pull]:
    """The open PRs into ``main``, with what ``plan`` needs (drafts and ``pr/hold`` read cheaply).

    A green ``merge-gate`` reads as ``pending`` while a ``required`` tier-1 check on the head is
    running again or did not pass: ``revoke`` only reacts to a run that ended without success.
    ``checks`` reads the check runs (the workflow's token, which has ``checks: read``; the merge
    token is not granted the Checks permission); ``gh`` when not given.
    """
    checks = checks or gh
    from scripts.ci_pr_relevance import MergeHistory

    history = MergeHistory(gh)  # snapshot reused only for queue planning, never for preflight
    state = throttle(gh)  # #2067: one read for the whole plan; re-read before each merge below
    pulls: list[Pull] = []
    for item in gh.pages(f"/pulls?state=open&base={BASE}"):
        number, sha = int(item["number"]), str(item["head"]["sha"])
        labels = frozenset(label["name"] for label in item.get("labels", []))
        if item.get("draft") or HOLD_NAMES & labels:
            pulls.append(Pull(number, sha, labels, bool(item.get("draft")), "skipped"))
            continue
        hold, override = _throttled(gh, number, labels, state)
        gate = gate_state(gh, sha)
        refusal = ""
        if gate == "success":
            problems = tier1_problems(checks.check_runs(sha), required)
            if problems:
                gate, refusal = "pending", f"tier 1: {problems[0]}"
        if gate == "success":
            # A green commit status alone does not prove the old PR remains
            # applicable after newer merges or linked Issue changes.
            from scripts.ci_pr_relevance import relevance_problems

            current = gh.call("GET", f"/pulls/{number}") or {}
            stale = relevance_problems(gh, current, history=history)
            if stale:
                gate, refusal = "pending", stale[0]
        if gate != "success":
            # One read, no wait: a conflict stops tier 1 itself, so it is reported either way.
            detail = gh.call("GET", f"/pulls/{number}") or {}
            conflicts = detail.get("mergeable") is False
            pulls.append(
                Pull(
                    number,
                    sha,
                    labels,
                    False,
                    gate,
                    conflicts=conflicts,
                    refusal=refusal,
                    hold=hold,
                    override=override,
                )
            )
            continue
        pull = gh.pull(number)
        pulls.append(
            Pull(
                number,
                sha,
                labels,
                False,
                gate,
                conflicts=pull.get("mergeable") is False,
                hold=hold,
                override=override,
            )
        )
    return pulls


def _commented(gh: GitHub, number: int, mark: str) -> bool:
    return any(mark in str(c.get("body") or "") for c in gh.pages(f"/issues/{number}/comments"))


def _comment_once(gh: GitHub, number: int, mark: str, text: str) -> None:
    """Comment ``text`` with ``mark`` unless a comment with ``mark`` is already there."""
    if not _commented(gh, number, mark):
        gh.comment(number, f"{text}\n\n{mark}")


def apply(
    gh: GitHub,
    steps: list[Step],
    run_url: str,
    *,
    dispatch_release: bool = True,
    required: list[str] | None = None,
    checks: GitHub | None = None,
    throttle_read: Callable[[], Throttle] | None = None,
) -> None:
    """Take the planned steps; a refused merge is commented once per head, not raised.

    A merge that an earlier merge of the run put in conflict (GitHub: not mergeable) or whose head
    moved (409) is skipped quietly: the next run sees the conflict, or the new head is judged again.

    Each merge first re-reads its PR (``still_mergeable``), so a ``pr/hold`` added while the run
    merges earlier PRs still stops it.

    ``dispatch_release``: dispatch each release workflow once, after the run's merges, when one of
    them touched its path (``RELEASES``). Only a merge made with the workflow's token needs it; a
    merge with the merge token pushes to ``main`` and so starts the release's own push trigger.
    """
    release: set[str] = set()
    failed_rechecks: list[int] = []
    for step in steps:
        n = step.number
        if step.action == "unqueue":
            try:
                gh.call("DELETE", f"/issues/{n}/labels/{QUEUE}")
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
        elif step.action == "pending":
            _pending(gh, n, step.sha, step.reason, run_url)
        elif step.action == "merge":
            if step.throttle and throttle_read is not None:
                # #2067: the state was read when the plan was made; a green night may have
                # lifted it (or a new red night tightened it) while this run merged others.
                try:
                    state = throttle_read()
                except Exception as exc:  # fail open: a read error is never a closure
                    print(
                        f"::warning::could not re-read the nightly state for #{n}; merging "
                        f"({type(exc).__name__}: {str(exc)[:160]})"
                    )
                    state = Throttle()
                if state.active:
                    print(f"merge: #{n} skipped ({state.why()}, re-read before merging)")
                    continue
            try:
                why = still_mergeable(gh, n, step.sha, required=required, checks=checks)
            except Exception as exc:
                # Fail closed for this candidate while processing later PRs. Record a
                # nonzero job outcome below: repeated auth/API failures must never look
                # like a healthy, successful merge sweep (#670 F7/F8).
                failed_rechecks.append(n)
                print(
                    f"merge: #{n} skipped (eligibility re-check failed: "
                    f"{type(exc).__name__}: {str(exc)[:180]})"
                )
                continue
            if why:
                print(f"merge: #{n} skipped ({why})")
                # The gate is still green on this head; say why the merger will not take it.
                # ``_pending`` re-reads: the PR may have closed or moved since the check.
                _pending(gh, n, step.sha, why, run_url)
                continue
            if step.override:
                # #2067: one audit comment per override, and the label goes away with the merge
                # so it cannot release a second one.
                _comment_once(
                    gh,
                    n,
                    OVERRIDE_MARK.format(sha=step.sha),
                    f"`{OVERRIDE}` by @{step.override}: merging this PR once while the nightly "
                    f"red-streak throttle holds feature merges. [Run]({run_url})",
                )
            try:
                gh.call("PUT", f"/pulls/{n}/merge", {"merge_method": "merge", "sha": step.sha})
            except urllib.error.HTTPError as exc:
                reason = _reason(exc)
                if exc.code == 409 or "not mergeable" in reason.lower():
                    print(f"merge: #{n} skipped ({exc.code}: {reason})")
                    continue
                _comment_once(
                    gh,
                    n,
                    REFUSED_MARK.format(action="merge", sha=step.sha),
                    f"The merger could not merge `{step.sha[:7]}` ({exc.code}: {reason}). "
                    f"A person merges it by hand while `{CONTEXT}` is green. [Run]({run_url})",
                )
                continue
            if step.override:
                try:
                    gh.call("DELETE", f"/issues/{n}/labels/{urllib.parse.quote(OVERRIDE, safe='')}")
                except urllib.error.HTTPError as exc:  # already gone: the merge is what matters
                    if exc.code != 404:
                        print(f"merge: #{n} merged, override label not removed ({exc.code})")
                except Exception as exc:
                    print(
                        f"merge: #{n} merged, override label not removed "
                        f"({type(exc).__name__}: {str(exc)[:120]})"
                    )
            if dispatch_release and len(release) < len(RELEASES):
                changed = gh.files(n)
                release |= {
                    workflow
                    for prefix, workflow in RELEASES
                    if any(path.startswith(prefix) for path in changed)
                }
        elif step.action == "conflict":
            _comment_once(
                gh,
                n,
                CONFLICT_MARK.format(sha=step.sha),
                f"This PR conflicts with `{BASE}`, so GitHub runs none of its `pull_request` "
                f"checks (tier 1) and nothing can pass it. Merge `{BASE}` into the branch and "
                f"resolve the conflict. [Run]({run_url})",
            )
    for _, workflow in RELEASES:
        if workflow not in release:
            continue
        try:
            gh.call("POST", f"/actions/workflows/{workflow}/dispatches", {"ref": BASE})
        except urllib.error.HTTPError as exc:  # the daily schedule releases it anyway
            print(f"merge: could not dispatch {workflow} ({exc.code})")
    if failed_rechecks:
        # Other eligible PRs and their release dispatches were processed. Report
        # the errors after the loop so an expired token/outage cannot yield green.
        failed = ", ".join(f"#{number}" for number in failed_rechecks)
        raise RuntimeError(f"merge: eligibility re-check failed for {failed}; job is not green")


def _reason(exc: urllib.error.HTTPError) -> str:
    try:
        return str(exc.read().decode("utf-8", "replace"))[:200]
    except Exception:  # the reason is only for the comment
        return str(exc.reason)


def hold_label_exists(gh: GitHub) -> bool:
    """Whether the repository has a label that stops the merger (``HOLD`` or its legacy name).

    With none, nobody can hold a PR, so a green one would merge whatever a person intended (#615).
    Only a 404 means "missing"; any other error is raised.
    """
    for name in (HOLD, *sorted(HOLD_NAMES - {HOLD})):
        try:
            gh.call("GET", f"/labels/{urllib.parse.quote(name, safe='')}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            raise
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    """Entry point for the gate workflow's ``merge`` job."""
    parser = argparse.ArgumentParser(prog="ci_merge", description="merge green PRs, oldest first")
    parser.add_argument("--dry-run", action="store_true", help="print the steps, write nothing")
    args = parser.parse_args(argv)
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_url = f"{server}/{gh.repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
    merge_token = os.environ.get("MERGE_WITH_TOKEN") == "true"
    required = [c for c in os.environ.get("REQUIRED_CHECKS", "check").split(",") if c]
    if not hold_label_exists(gh):
        print(
            f"::error::the repository has no `{HOLD}` (or legacy) label: merging is stopped (#615)"
        )
        return 1
    reader = os.environ.get("CHECKS_TOKEN")
    checks = GitHub(gh.repo, reader) if reader else gh
    steps = plan(facts(gh, required, checks))
    for step in steps:
        print(
            f"{'would ' if args.dry_run else ''}{step.action} #{step.number} "
            f"({step.sha[:7]}): {step.reason}"
        )
    if not steps:
        print("merge: nothing to do")
    if not args.dry_run:
        apply(
            gh,
            steps,
            run_url,
            dispatch_release=not merge_token,
            required=required,
            checks=checks,
            throttle_read=lambda: throttle(gh),
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
