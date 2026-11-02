"""The nightly's cheap-first stage chain and its receipt (#2096).

A night used to run its tiers in parallel: ``check`` (``make check``) and the deterministic
fake-backend missions ran beside ``soak`` and ``live``, so a broken deterministic case could not
stop the soak from spending up to 300 model calls, or the live tests from spending more. The
``preflight`` job runs the deterministic stages first, records what they proved as one receipt, and
``soak`` and ``live`` require its success — a failure aborts the night before a single live call is
spent.

The receipt is the run summary's stage chain and the artifact a later reader can check:

    {"stage": "preflight", "started_at": "...", "spent_calls": 0, "skipped_reason": "",
     "artifact_digest": "<sha256 of the stage results>", "state": "PASS", "results": {...}}

``spent_calls`` is zero by construction: every stage in this job is deterministic and calls no
model. A stage that did not run (a duplicate night's ``night`` guard, a skipped upstream) is
``BLOCKED`` with the reason, never green: a skipped stage is not proven.

``--seed-failure`` is the acceptance probe: a trusted operator can ask this stage to fail on a
real dispatch, so the chain's skip behaviour is observable in a run link rather than only in a
test. It writes the same ``BLOCKED`` receipt with ``seeded: preflight`` in the reason, and
``soak``/``live`` never start, so the probe cannot spend a model call.

Standard library only; the verdict is a pure function, tested offline.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

STAGE = "preflight"
# Every job this stage rests on. All of them are model-free: `check` is `make check`, and the
# fake-backend missions execute the deterministic cases against a fake agent.
UPSTREAM = ("check", "missions-fake")
MAX_TEXT = 200


def _flat(value: Any) -> str:
    """Bound and flatten caller-visible text so no reason can inject Markdown."""
    return " ".join(str(value).split())[:MAX_TEXT]


def _results(needs: Mapping[str, Any]) -> dict[str, str]:
    """Each upstream job's own result; a job that never ran reads as ``missing``."""
    found: dict[str, str] = {}
    for name in UPSTREAM:
        job = needs.get(name)
        result = job.get("result") if isinstance(job, Mapping) else None
        found[name] = _flat(result) if isinstance(result, str) and result else "missing"
    return found


def receipt(
    needs: Mapping[str, Any], *, started_at: datetime, seeded: str | None = None
) -> dict[str, Any]:
    """The stage's receipt: what it proved, what it cost, and why it stopped, if it did.

    ``seeded`` marks an acceptance probe (a trusted operator asked this stage to fail so the
    chain's skip behaviour can be observed on a real run). It blocks the stage exactly as a real
    failure does, spends no model call, and is named in the reason so a receipt can never pass
    for an accident (#2096).
    """
    results = _results(needs)
    failed = [name for name, result in results.items() if result != "success"]
    digest = hashlib.sha256(
        json.dumps(
            {"stage": STAGE, "results": results, "seeded": seeded or ""}, sort_keys=True
        ).encode("utf-8")
    ).hexdigest()
    real = "; ".join(f"{name} {results[name]}" for name in failed)
    if seeded:
        reason = f"seeded failure ({seeded}, acceptance probe)"
        reason = f"{reason}; {real}" if real else reason
    else:
        reason = real
    return {
        "stage": STAGE,
        "started_at": started_at.isoformat(),
        "spent_calls": 0,
        "seeded": seeded or "",
        "skipped_reason": reason,
        "artifact_digest": digest,
        "state": "BLOCKED" if (failed or seeded) else "PASS",
        "results": results,
    }


def summary(document: Mapping[str, Any]) -> str:
    """The stage chain as it belongs in the run summary and the night's report."""
    state = _flat(document.get("state"))
    found = document.get("results")
    results: Mapping[Any, Any] = found if isinstance(found, Mapping) else {}
    spent = document.get("spent_calls", 0)
    lines = [
        f"### {STAGE}: {state}",
        "",
        "| Stage | Result | Model calls |",
        "|---|---|---|",
        "| " + STAGE + " | " + state + " | " + str(spent) + " |",
    ]
    for name, result in results.items():
        lines.append(f"| {name} | {_flat(result)} | 0 |")
    if document.get("skipped_reason"):
        lines += ["", f"Stopped before the live stages: {_flat(document['skipped_reason'])}."]
    lines += [
        "",
        f"Evidence digest: `{_flat(document.get('artifact_digest'))}` "
        f"(started {_flat(document.get('started_at'))}).",
    ]
    return "\n".join(lines)


def _started(text: str | None) -> datetime:
    """The step's start instant from ``GITHUB_RUN_STARTED_AT``-style text, or now."""
    if text:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            parsed = None
        if parsed is not None and parsed.utcoffset() == UTC.utcoffset(None):
            return parsed
    return datetime.now(UTC)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--needs", required=True, help="toJSON(needs) of the preflight job")
    parser.add_argument("--out", required=True, help="where to write the receipt JSON")
    parser.add_argument("--started-at", help="the step's start instant (UTC ISO); defaults to now")
    parser.add_argument(
        "--seed-failure",
        action="store_true",
        help="acceptance probe: block this stage on purpose, spending no model call (#2096)",
    )
    args = parser.parse_args(argv)
    try:
        needs = json.loads(args.needs)
    except ValueError:
        needs = {}
    document = receipt(
        needs if isinstance(needs, Mapping) else {},
        started_at=_started(args.started_at or os.environ.get("GITHUB_RUN_STARTED_AT")),
        seeded=STAGE if args.seed_failure else None,
    )
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(document, handle, indent=2, sort_keys=True)
        handle.write("\n")
    text = summary(document)
    print(text)
    shared = os.environ.get("GITHUB_STEP_SUMMARY")
    if shared:
        with open(shared, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    # A BLOCKED stage is the whole point of the chain: it fails here, so `soak` and `live` are
    # skipped rather than run after a deterministic stage already broke.
    return 0 if document["state"] == "PASS" else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
