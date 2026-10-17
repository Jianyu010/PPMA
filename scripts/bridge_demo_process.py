"""Owned-process bookkeeping for the local Bridge demo; never kill by port alone."""

import ctypes
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


_CHILDREN: dict[int, subprocess.Popen[Any]] = {}
_CHILD_IDENTITIES: dict[int, str] = {}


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
    if sys.platform.startswith("linux"):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            # /proc/<pid>/stat field 22 is starttime in clock ticks. Split after the
            # final ')' because the process name itself may contain spaces/parentheses.
            tail = stat[stat.rfind(")") + 2 :].split()
            return f"linux:{tail[19]}"
        except (OSError, IndexError):
            return None
    result = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, check=False
    )
    return result.stdout.strip() or None


def alive(record: dict[str, Any]) -> bool:
    """Whether a saved process is still the same instance."""
    pid = int(record["pid"])
    child = _CHILDREN.get(pid)
    if child is not None:
        if child.poll() is not None:
            _CHILDREN.pop(pid, None)
            _CHILD_IDENTITIES.pop(pid, None)
            return False
        return _CHILD_IDENTITIES.get(pid) == record["identity"]
    return bool(identity(pid) == record["identity"])


def check_ports(ports: list[int]) -> None:
    """Refuse duplicate or occupied ports before starting any service."""
    duplicates = sorted({port for port in ports if ports.count(port) > 1})
    if duplicates:
        rendered = ", ".join(str(port) for port in duplicates)
        raise RuntimeError(f"Configured demo ports must be unique; duplicate port(s): {rendered}.")
    for port in ports:
        with socket.socket() as sock:
            try:
                if sys.platform == "win32":
                    # A connect probe distinguishes a live TCP listener from stale
                    # TIME_WAIT state without using unsafe SO_REUSEADDR semantics.
                    if sock.connect_ex(("127.0.0.1", port)) == 0:
                        raise RuntimeError(
                            f"Port {port} is occupied. Stop the previous demo first."
                        )
                else:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    sock.bind(("127.0.0.1", port))
            except RuntimeError:
                raise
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


@contextmanager
def launcher_lock(path: Path, *, blocking: bool = False) -> Iterator[None]:
    """Lock a launcher coordination file; optionally wait for short state critical sections."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    stream = os.fdopen(fd, "r+b", buffering=0)
    locked = False
    try:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
                msvcrt.locking(stream.fileno(), mode, 1)
            else:
                import fcntl

                flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
                fcntl.flock(stream.fileno(), flags)
        except OSError as exc:
            raise RuntimeError("Another demo launcher command is already running.") from exc
        locked = True
        yield
    finally:
        if locked:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt

                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        stream.close()


def spawn(name: str, args: list[str], cwd: Path, env: dict[str, str], root: Path) -> dict[str, Any]:
    """Launch with logs and a verifiable process identity."""
    creationflags = (
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if sys.platform == "win32" else 0
    )
    with (root / "logs" / f"{name}.log").open("ab") as log:
        process = subprocess.Popen(
            args,
            cwd=cwd,
            env=env,
            stdout=log,
            stderr=log,
            creationflags=creationflags,
            start_new_session=sys.platform != "win32",
        )
    _CHILDREN[process.pid] = process
    stamp = identity(process.pid)
    if stamp is None:
        process.terminate()
        process.wait(timeout=5)
        _CHILDREN.pop(process.pid, None)
        raise RuntimeError(f"{name} did not start; check {root / 'logs' / (name + '.log')}")
    _CHILD_IDENTITIES[process.pid] = stamp
    return {"name": name, "pid": process.pid, "identity": stamp}


def _graceful_windows_stop(pid: int) -> bool:
    """Ask a Windows process group to stop via CTRL_BREAK_EVENT when available."""
    event = getattr(signal, "CTRL_BREAK_EVENT", None)
    if event is None:
        return False
    try:
        os.kill(pid, event)
        return True
    except (OSError, ValueError):
        return False


def stop(records: list[dict[str, Any]]) -> None:
    """Stop only owned instances (and their children, including Windows venv launchers)."""
    remaining = []
    for record in reversed(records):
        if not alive(record):
            continue
        pid = int(record["pid"])
        if sys.platform == "win32":
            graceful_sent = _graceful_windows_stop(pid)
            if graceful_sent:
                for _ in range(30):
                    if not alive(record):
                        break
                    time.sleep(0.1)
            if alive(record):
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False
                )
                for _ in range(20):
                    if not alive(record):
                        break
                    time.sleep(0.1)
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
            if alive(record):
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    continue
                except PermissionError:
                    remaining.append(str(record["name"]))
                    continue
                for _ in range(20):
                    if not alive(record):
                        break
                    time.sleep(0.1)
        if alive(record):
            remaining.append(str(record["name"]))
    if remaining:
        raise RuntimeError("Could not stop owned services: " + ", ".join(remaining))
