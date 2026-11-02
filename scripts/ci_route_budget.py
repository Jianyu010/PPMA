"""The wall-clock ceiling a release-matrix row allows the route this executor was handed (#1284).

The Stage-B receipt records the ceiling the coordinator enforced; the release matrix refuses a
receipt whose ``budget.timeout_seconds`` exceeds its row's, so a fixed 9000 could prove no Linux
row at all (2700 for ``synthetic-soak``, 3600 for ``offline-check``). The manifest is the release
contract, and the executor already fetched the tested tree, so the bound is read from it rather
than restated in the workflow. A route no row names keeps the coordinator's own default.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

DEFAULT_SECONDS = 9000
"""``scripts/ci_e2e_evidence.py --timeout-seconds``'s own default, for a route no row names."""


def route_ceiling(manifest: Path, route: str) -> int:
    """The tightest ``timeout_seconds`` of every row that names ``route`` as its evidence."""
    rows = json.loads(manifest.read_text(encoding="utf-8"))["rows"]
    bounds = [
        row.get("timeout_seconds")
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("evidence"), dict)
        and row["evidence"].get("route") == route
    ]
    if not bounds:
        return DEFAULT_SECONDS
    # ``type(...) is int`` rather than ``isinstance``: a JSON ``true`` is an int subclass, and a
    # stray boolean would otherwise become a one-second ceiling (review F4). A row that names the
    # route but omits the key lands in the same refusal instead of a KeyError.
    valid_bounds: list[int] = []
    for bound in bounds:
        if isinstance(bound, bool) or not isinstance(bound, int) or bound <= 0:
            raise SystemExit(f"the manifest's bound for route {route!r} is not a positive integer")
        valid_bounds.append(bound)
    return min(valid_bounds)


def main() -> None:
    """Print the bound so the workflow can hand it to the coordinator."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--route", required=True)
    args = parser.parse_args()
    print(route_ceiling(args.manifest, args.route))


if __name__ == "__main__":
    main()
