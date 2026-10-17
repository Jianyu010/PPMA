"""Owned-process bookkeeping for the local Bridge demo; never kill by port alone."""

import ctypes
import json
import os
import signal
import socket
import subprocess
import tempfile
import sys
import time
from pathlib import Path
from typing import Any


_CHILDREN: dict[int, subprocess.Popen[Any]] = {}


def identity(pid: int) -> str | None:
    """Process creation identity prevents stale PID files from stopping unrelated apps."""
    if sys.platform == "win32":
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [
            ctypes.POINTER(wintypes.FILETIME)
        ] * 4
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        created, exited, system, user = (wintypes.FILETIME() for _ in range(4))
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
                return None
            if not kernel.GetProcessTimes(
                handle, *(ctypes.byref(value) for value in (created, exited, system, user))
            ):
                return None
            return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
        finally:
            kernel.CloseHandle(handle)
    child = _CHILDREN.get(pid)
    if child is not None and child.poll() is not None:
        _CHILDREN.pop(pid, None)
        return None
    result = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, check=False
    )
    return result.stdout.strip() or None


def alive(record: dict[str, Any]) -> bool:
    """Whether a saved process is still the same instance."""
    return bool(identity(int(record["pid"])) == record["identity"])


def check_ports(ports: list[int]) -> None:
    """Refuse duplicate or occupied ports before starting any service."""
    duplicates = sorted({port for port in ports if ports.count(port) > 1})
    if duplicates:
        rendered = ", ".join(str(port) for port in duplicates)
        raise RuntimeError(f"Configured demo ports must be unique; duplicate port(s): {rendered}.")
    for port in ports:
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError as exc:
                raise RuntimeError(
                    f"Port {port} is occupied. Stop the previous demo first."
                ) from exc


def save(path: Path, value: Any) -> None:
    """Write private local settings/bookkeeping; callers never print credentials."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def spawn(name: str, args: list[str], cwd: Path, env: dict[str, str], root: Path) -> dict[str, Any]:
    """Launch without a visible console, retaining logs and a verifiable process identity."""
    with (root / "logs" / f"{name}.log").open("ab") as log:
        process = subprocess.Popen(
            args,
            cwd=cwd,
            env=env,
            stdout=log,
            stderr=log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=sys.platform != "win32",
        )
    _CHILDREN[process.pid] = process
    stamp = identity(process.pid)
    if stamp is None:
        process.terminate()
        process.wait(timeout=5)
        _CHILDREN.pop(process.pid, None)
        raise RuntimeError(f"{name} did not start; check {root / 'logs' / (name + '.log')}")
    return {"name": name, "pid": process.pid, "identity": stamp}


def stop(records: list[dict[str, Any]]) -> None:
    """Stop only owned instances (and their children, including Windows venv launchers)."""
    remaining = []
    for record in reversed(records):
        if not alive(record):
            continue
        pid = int(record["pid"])
        if sys.platform == "win32":
            # Give FastAPI/application lifespans a chance to close cleanly before forcing the tree.
            subprocess.run(["taskkill", "/PID", str(pid), "/T"], capture_output=True, check=False)
        else:
            try:
                os.killpg(pid, signal.SIGTERM)
            except ProcessLookupError:
                continue
            except PermissionError:
                remaining.append(str(record["name"]))
                continue
        for _ in range(30):
            if not alive(record):
                break
            time.sleep(0.1)
        if sys.platform == "win32" and alive(record):
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False
            )
            for _ in range(20):
                if not alive(record):
                    break
                time.sleep(0.1)
        if alive(record):
            remaining.append(str(record["name"]))
    if remaining:
        raise RuntimeError("Could not stop owned services: " + ", ".join(remaining))
