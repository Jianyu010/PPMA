"""Atomic owner-only JSON files for App pairing and local host configuration."""

import json
import os
import secrets
from contextlib import suppress
from pathlib import Path
from typing import Any


def write_private(path: Path, body: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    while True:
        temp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        try:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        break
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(body, stream)
        temp.replace(path)
    except BaseException:
        with suppress(OSError):
            temp.unlink()
        raise
