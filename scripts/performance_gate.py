"""Bounded offline API regression budget; provider latency is measured separately."""

from __future__ import annotations

import json
import math
import platform
import statistics
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from ppma.bootstrap import build
from ppma_contracts.ids import new_ulid
from scripts.quality_evidence import source_identity


def percentile(samples: list[float], fraction: float) -> float:
    """Use nearest rank; never silently accept an empty benchmark."""
    if not samples or not 0 < fraction <= 1:
        raise ValueError("nonempty samples and fraction in (0, 1] required")
    if any(not math.isfinite(value) or value < 0 for value in samples):
        raise ValueError("latencies must be finite and nonnegative")
    return sorted(samples)[math.ceil(len(samples) * fraction) - 1]


def run(out: Path, count: int = 200, p95_limit_ms: float = 100) -> dict[str, Any]:
    """Measure admission plus an explicit drain; assert each synthetic event is committed."""
    if count < 20 or not math.isfinite(p95_limit_ms) or p95_limit_ms <= 0:
        raise ValueError("at least 20 samples and a finite positive budget required")
    auth = {"Authorization": "Bearer offline-performance"}
    samples: list[float] = []
    with tempfile.TemporaryDirectory() as directory:
        app = build("demo", sandbox_root=Path(directory), inference="builtin")
        with TestClient(app) as client:
            response = client.put(
                "/v0/apps/perf/manifest",
                headers=auth,
                json={
                    "app": "perf",
                    "version": "1.0.0",
                    "display_name": "Performance fixture",
                    "emits": [
                        {
                            "type": "perf.observed",
                            "description": "Synthetic observation",
                            "payload_schema": {"type": "object"},
                        }
                    ],
                },
            )
            response.raise_for_status()
            started = time.perf_counter()
            for index in range(count + 20):
                before = time.perf_counter()
                response = client.post(
                    "/v0/spaces/demo/messages",
                    headers=auth,
                    json={
                        "messages": [
                            {
                                "id": new_ulid(),
                                "kind": "event",
                                "type": "perf.observed",
                                "space": "demo",
                                "source": {"app": "perf", "app_version": "1.0.0"},
                                "occurred_at": datetime.now(UTC).isoformat(),
                                "payload": {"index": index},
                            }
                        ],
                    },
                )
                response.raise_for_status()
                if index >= 20:
                    samples.append((time.perf_counter() - before) * 1000)
            drained = client.post("/_demo/drain", json={"timeout": 10})
            drained.raise_for_status()
            elapsed = time.perf_counter() - started
            ledger = client.get("/_demo/ledger?limit=10000").json()["entries"]
            events = [e for e in ledger if e["kind"] == "event" and e["type"] == "perf.observed"]
            assert len(events) == count + 20, "benchmark lost events"
            assert not any(e["kind"] == "failure" for e in ledger), "benchmark trigger failed"
    result: dict[str, Any] = {
        "profile": "demo/builtin",
        "samples": count,
        "warmup": 20,
        "p50_ms": statistics.median(samples),
        "p95_ms": percentile(samples, 0.95),
        "p95_limit_ms": p95_limit_ms,
        "elapsed_seconds": elapsed,
        "python": platform.python_version(),
        "platform": platform.system(),
        **source_identity(),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    assert result["p95_ms"] <= p95_limit_ms, "offline admission P95 budget exceeded"
    assert elapsed <= 30, "offline admission/drain budget exceeded"
    return result


if __name__ == "__main__":
    print(json.dumps(run(Path(".data/ci/performance.json"))))
