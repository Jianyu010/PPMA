"""Public, evidence-only collection health for the static PPMA dashboard.

A missing GitHub response, cursor, or history store is unknown, never a zero.
No authentication material or arbitrary HTTP response headers enter the export.
"""
from __future__ import annotations

from datetime import datetime
import re

from .ci_lanes import LANES
from .daily_history import totals

_RESOURCE = re.compile(r"[A-Za-z0-9_-]{1,32}\Z")
_FINISHED = {"end", "done"}
_STOP_REASONS = _FINISHED | {"pages", "network", "server", "rate_limited", "unauthorized", "error", "forbidden"}


def _count(value):
    return value if type(value) is int and value >= 0 else None


def collection_quality(gh, doc, *, coverage, history_enabled, history_summary=None,
                       history_store=None, completed_at=None):
    """Normalize existing collector evidence without further GitHub API requests."""
    observed = {}
    for resource, fields in (getattr(gh, "rate", None) or {}).items():
        if not isinstance(resource, str) or not _RESOURCE.fullmatch(resource) or not isinstance(fields, dict):
            continue
        observed[resource] = {key: _count(fields.get(key)) for key in ("limit", "remaining", "reset")}

    status = (doc.get("quality") or {}).get("status")
    lanes = {}
    for key, _ in LANES:
        if status != "available" or key not in (coverage or {}):
            lanes[key] = {"state": "unknown", "since": None}
        elif coverage[key] is None:
            lanes[key] = {"state": "complete", "since": None}
        else:
            try:
                since = datetime.fromisoformat(coverage[key]).isoformat()
            except (TypeError, ValueError):
                lanes[key] = {"state": "unknown", "since": None}
            else:
                lanes[key] = {"state": "partial", "since": since}

    history = {"state": "unconfigured" if not history_enabled else "unknown",
               "first_day": None, "final_through": None, "backfilled": None,
               "items_complete": None, "sync": {key: None for key in ("runs", "prs", "issues")}}
    if history_enabled and history_store is not None:
        known = totals(history_store)
        history.update({"first_day": known["first_day"], "final_through": known["final_through"],
                        "backfilled": known["backfilled"], "items_complete": known["items_complete"]})
    if history_enabled and isinstance(history_summary, dict):
        for key in ("runs", "prs", "issues"):
            reason = history_summary.get(key + "_stop")
            history["sync"][key] = reason if reason in _STOP_REASONS else "unknown"
        history["state"] = ("complete" if all(history["sync"][k] in _FINISHED
                                            for k in history["sync"]) else "partial")

    sections = {}
    for key, value in (doc.get("sections") or {}).items():
        raw = value.get("status") if isinstance(value, dict) else None
        sections[key] = raw if raw in ("ok", "partial", "error") else "unknown"
    for key in ("issues", "prs"):
        sections.setdefault(key, "ok" if doc.get(key) is not None else "unknown")
    sections["actions"] = ("ok" if status == "available" else "unknown")
    if any(lane["state"] != "complete" for lane in lanes.values()):
        if status == "available":
            sections["actions"] = "partial"

    return {"generated_at": doc.get("generated_at"), "completed_at": completed_at,
            "api_calls": _count(getattr(gh, "calls", None)), "rate": observed,
            "history": history, "lane_coverage": lanes, "sections": sections}
