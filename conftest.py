"""Make the ``tests`` package importable from test modules.

``--import-mode=importlib`` (pyproject) does not put the repository root on ``sys.path``, so a
helper module such as ``tests.persistence.kit`` cannot be imported by name from ``tests/adapters/``
without this. Nothing else here wants a name on ``sys.path``.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
