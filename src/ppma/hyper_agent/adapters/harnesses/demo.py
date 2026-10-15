"""Bounded hand-written dispatch fixtures; no tool executes and results remain proposals."""

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from ppma.hyper_agent.ports import (
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    ModelProvenance,
    Usage,
)


class DemoHarness:
    """Draft only within the accepted context; otherwise return a read-only data review."""

    def __init__(self, *, clock: Callable[[], datetime]) -> None:
        self._clock = clock

    @property
    def name(self) -> str:
        return "builtin:demo-health"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        scope = next(
            (
                json.loads(item.content)
                for item in envelope.context
                if item.ref == "authorized_scope"
            ),
            None,
        )
        proposed = None
        if scope is not None:
            start = scope["slot"]["start"]
            matches = scope.get("matches") or []
            labels = [
                matches[index]["label"] if index < len(matches) else scope.get("label") or start
                for index in range(len(scope["recipients"]))
            ]
            proposed = {
                "commands": [
                    {
                        "target": "mail",
                        "type": "mail.send",
                        "slot": scope["slot"],
                        "args": {
                            "to": address,
                            "subject": scope["subject"],
                            "body": (
                                f"Hey {address.split('@')[0].title()} - "
                                f"up for tennis on {labels[index]}? Let me know!"
                            ),
                            "thread_id": scope.get("thread_id")
                            or "tennis-" + datetime.fromisoformat(start).strftime("%a").lower(),
                        },
                    }
                    for index, address in enumerate(scope["recipients"])
                ]
            }
            report = (
                "Drafts prepared for the named contacts and selected slot. Review them in mail."
            )
        else:
            # A re-check whose findings did not change reports nothing; the Core records its
            # completion quietly instead of surfacing another brief.
            quiet = any(
                item.ref == "brief" and item.content == "quiet" for item in envelope.context
            )
            report = "" if quiet else _review(envelope)
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report=report,
            evidence=tuple(item.ref for item in envelope.context),
            proposed_delta=proposed,
            artifacts=(),
            log="hand-written inference fixture; no tools executed",
            usage=Usage(),
            provenance=ModelProvenance(adapter=self.name, model="hand-written", at=self._clock()),
        )


def _review(envelope: DispatchEnvelope) -> str:
    """One sentence over the app's observations; never a diagnosis."""
    window: dict[str, Any] = {}
    records: list[dict[str, Any]] = []
    for item in envelope.context:
        try:
            value = json.loads(item.content)
        except ValueError:
            continue
        if item.ref == "watch":
            window = value
        elif isinstance(value, dict) and "type" in value:
            records.append(value)
    if not window:
        return "No health observations to review."
    since = datetime.fromisoformat(window["since"])
    hours = round((datetime.fromisoformat(window["until"]) - since).total_seconds() / 3600)
    after = [r for r in records if datetime.fromisoformat(r["occurred_at"]) >= since]
    readings = sum(
        len(r["payload"].get("values", [])) for r in after if r["type"] == "health.vitals_recorded"
    )
    further = sum(
        r["type"] == "health.anomaly_detected" and datetime.fromisoformat(r["occurred_at"]) > since
        for r in after
    )
    finding = f"{further} further episode(s) reported" if further else "no further episodes"
    resting = [
        sample["value"]
        for r in records
        if r["type"] == "health.vitals_recorded" and r["payload"].get("kind") == "heart_rate"
        for sample in r["payload"].get("values", [])
    ]
    pulse = f"; resting HR {round(sum(resting) / len(resting))}" if resting else ""
    return (
        f"{hours} h since the episode, {readings} readings: {finding}{pulse}.\n\n"
        "This is a watch on the health app's data, not a diagnosis. "
        "If you feel unwell, talk to a doctor."
    )
