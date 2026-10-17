"""Native pairing compatibility against the installed north contract version."""

import re

from ppma_contracts import __version__

DEFAULT_SPACE = "me"


def compatible(protocol: int, contract_version: str) -> bool:
    """Pairing v1 supports released north contracts from 0.3 through this package."""
    if protocol != 1 or not re.fullmatch(r"\d+\.\d+\.\d+", contract_version):
        return False
    candidate = tuple(map(int, contract_version.split(".")))
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)", __version__)
    if match is None:
        return False
    current = tuple(map(int, match.groups()))
    return candidate[0] == current[0] == 0 and (0, 3, 0) <= candidate <= current
