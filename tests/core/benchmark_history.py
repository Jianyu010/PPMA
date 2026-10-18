"""Reproduce #294's payload scaling: uv run --locked python -m tests.core.benchmark_history.

Reports serialized values actually returned/read and passed to the store commit, not SQLite
page/WAL bytes or end-to-end model latency. Initial history creation is outside the hot-path
measurement. No live models, network, or user data.
"""

import asyncio
import json

from tests.core.test_history import measure


async def main() -> None:
    rows = [await measure(count) for count in (10, 1000, 10000)]
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
