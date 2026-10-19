"""A fake-agent backend for connector acceptance; its commands still pass through the real Core."""

import argparse
import os
from datetime import UTC, datetime, timedelta
from typing import Any

import uvicorn

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.fake import FakeAgent, block_value
from ppma.hyper_agent.ports.ask import AskRequest


def agent() -> FakeAgent:
    issued = False

    def decide(request: AskRequest) -> dict[str, Any]:
        nonlocal issued
        contents = "\n".join(
            block.content for block in request.context if block.label == "SURFACE_EXTERNAL"
        )
        commands = []
        if not issued and "bridge-calendar-create" in contents:
            issued = True
            start = (datetime.now(UTC) + timedelta(days=1)).replace(
                minute=0, second=0, microsecond=0
            )
            commands.append(
                {
                    "target": "gcal",
                    "type": "gcal.add_block",
                    "about": [],
                    "args": {
                        "title": "PPMA bridge test block",
                        "start": start.isoformat(),
                        "end": (start + timedelta(hours=1)).isoformat(),
                    },
                    "confidence": 0.9,
                    "reason": "Explicit connector conformance request.",
                }
            )
        return {
            "review": "Offline connector acceptance fixture.",
            "commands": commands,
            "dispatch": None,
            "plans": [],
            "unmet": [],
            "silence": None if commands else "No test request.",
        }

    def record(request: AskRequest) -> dict[str, Any]:
        event = block_value(request, "EVENT")
        payload = event.get("payload", {}) if isinstance(event, dict) else {}
        text = payload.get("text") if isinstance(payload, dict) else None
        return {
            "category": "fact",
            "text": text or "Connector test observation.",
            "data": {},
            "asserted": False,
        }

    def extract(request: AskRequest) -> dict[str, Any]:
        return {"records": [record(request)], "other_categories": []}

    def intake(request: AskRequest) -> dict[str, Any]:
        """The one ask a ``user.*`` event gets (#858): the same record, observed once."""
        return {
            "records": [record(request)],
            "other_categories": [],
            "apply": [
                {
                    "verb": "observe",
                    "args": {"record": 0, "confidence": 0.6},
                    "reason": "fake agent: observe each record",
                }
            ],
            "deviations": [],
        }

    return FakeAgent({"command.decide": decide, "ingest.extract": extract, "ingest.intake": intake})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    from pathlib import Path

    app = build(data_dir=Path(args.data_dir), agent_instance=agent(), auth="strict")
    assert os.environ.get("PPMA_OWNER_TOKEN")
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, log_level="error")
