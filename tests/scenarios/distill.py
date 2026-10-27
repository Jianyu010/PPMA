"""Turn a recorded manual run into a probation `case.yaml` draft (#1291, spec §6, §14).

The input is an export zip (`ppma export`, spec `export-format.md` 1): its ledger rows hold the
owner's `user.request` texts and the app events the run saw. The draft is a starting point, not a
regression: it is `status: probation`, its predicates are obvious ledger counts for the author to
sharpen, and it replays those steps on the fake profile (`tests.scenarios.fake_entrypoint`), so
the draft is executable from the start without a live backend. Only synthetic recordings may be
distilled into a checked-in case; a recording with a real person's data stays on the tester's
machine. No model, server or browser is contacted.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from tests.scenarios.schema import ValidationProblem

INTERNAL_PREFIXES = ("user.", "command.", "ui.", "system.")
MAX_TITLE = 80
# A distilled case replays the recording's own steps on the fake profile, so the draft is
# executable from the first minute instead of waiting for an author to write an entrypoint.
FAKE_ENTRYPOINT = "tests/scenarios/fake_entrypoint.py::run_case"


def _ledger_rows(recording: Path) -> list[dict[str, Any]]:
    """Read `ledger/events.jsonl` from an export zip, in ledger order."""
    try:
        with zipfile.ZipFile(recording) as archive:
            member = next(
                (name for name in archive.namelist() if name.endswith("ledger/events.jsonl")),
                None,
            )
            if member is None:
                raise ValidationProblem(f"{recording}: no ledger/events.jsonl in the export")
            text = archive.read(member).decode("utf-8")
    except (OSError, UnicodeError, zipfile.BadZipFile) as exc:
        raise ValidationProblem(f"{recording}: unreadable export: {exc}") from exc
    rows: list[dict[str, Any]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValidationProblem(f"{recording}: ledger line {number}: {exc}") from exc
        if not isinstance(row, dict) or not isinstance(row.get("message"), dict):
            raise ValidationProblem(f"{recording}: ledger line {number}: no message envelope")
        rows.append(row)
    return rows


def _steps(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], set[str]]:
    """Map recorded messages to case steps, and collect the app event types seen."""
    steps: list[dict[str, Any]] = []
    app_types: set[str] = set()
    for row in rows:
        message = row["message"]
        kind = message.get("kind")
        event_type = message.get("type")
        payload = message.get("payload") or {}
        if not isinstance(event_type, str) or not isinstance(payload, dict):
            continue
        if kind == "event" and event_type == "user.request":
            text = payload.get("text")
            if isinstance(text, str) and text.strip():
                step = {"request": text.strip()}
                if not steps or steps[-1] != step:
                    steps.append(step)
            continue
        if kind != "event" or event_type.startswith(INTERNAL_PREFIXES):
            continue
        source = message.get("source")
        if not isinstance(source, str) or not source:
            continue
        app_types.add(event_type)
        steps.append({"event": {"app": source, "type": event_type, "payload": payload}})
    return steps, app_types


def distill(
    recording: Path,
    *,
    case_id: str,
    scenario: str,
    synthetic: bool,
    title: str | None = None,
) -> dict[str, Any]:
    """Return a schema-valid `case.yaml` mapping for the author to review and sharpen."""
    if not synthetic:
        raise ValidationProblem(
            "distill needs --synthetic: only a made-up recording may become a checked-in case"
        )
    steps, app_types = _steps(_ledger_rows(recording))
    if not steps:
        raise ValidationProblem(f"{recording}: no user requests or app events to distill")
    first = next(
        (item["request"] for item in steps if "request" in item), f"{scenario}/{case_id} draft"
    )
    predicates: list[dict[str, Any]] = []
    if app_types:
        predicates.append(
            {"ledger": {"kind": "event", "type": sorted(app_types)[0], "count": ">=1"}}
        )
    else:
        predicates.append({"ledger": {"kind": "event", "type": "user.request", "count": ">=1"}})
    return {
        "id": case_id,
        "title": (title or f"Distilled: {first}")[:MAX_TITLE],
        "tier": "weekly",
        "status": "probation",
        "implementation": "automated",
        "differs_by": "route",
        "platforms": ["linux"],
        "backends": ["fake"],
        "budget": {"calls": 1, "minutes": 2},
        "setup": {},
        "steps": steps,
        "predicates": predicates,
        "source_tests": [],
        "entrypoint": FAKE_ENTRYPOINT,
    }


def write_draft(draft: dict[str, Any], out: Path) -> None:
    """Write the draft where `cases/<id>/case.yaml` would live; never overwrite silently."""
    if out.exists():
        raise ValidationProblem(f"{out}: refusing to overwrite an existing case")
    out.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# Draft from a synthetic recording (#1291). It replays these steps on the fake\n"
        "# profile already; sharpen the predicates, then promote a live case separately.\n"
    )
    out.write_text(header + yaml.safe_dump(draft, sort_keys=False, allow_unicode=True), "utf-8")
