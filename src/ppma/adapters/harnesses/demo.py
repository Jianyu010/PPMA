"""Bounded hand-written dispatch fixtures; no tool executes and results remain proposals."""

import json
from collections.abc import Callable
from datetime import datetime

from ppma.gateway import DispatchEnvelope, DispatchOutcome, DispatchResult, ModelProvenance, Usage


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
            start, end = scope["slot"]["start"], scope["slot"]["end"]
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
                                f"up for tennis from {start} to {end}? Let me know!"
                            ),
                            "thread_id": scope.get("thread_id")
                            or "tennis-" + datetime.fromisoformat(start).strftime("%a").lower(),
                        },
                    }
                    for address in scope["recipients"]
                ]
            }
            report = (
                "Drafts prepared for the named contacts and selected slot. Review them in mail."
            )
        else:
            report = "Review of the health app's recorded observations\n\n" + "\n".join(
                item.content for item in envelope.context
            )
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
