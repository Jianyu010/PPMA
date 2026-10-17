"""Owned-process bookkeeping for the local Bridge demo; never kill by port alone."""

import ctypes
import errno
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

_CHILDREN: dict[int, subprocess.Popen[Any]] = {}
_CHILD_IDENTITIES: dict[int, str] = {}


class LauncherBusy(RuntimeError):
    """A non-blocking launcher coordination lock is already held."""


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
        return bool(_CHILD_IDENTITIES.get(pid) == record["identity"])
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


def _lock_is_busy(exc: OSError) -> bool:
    """Recognize the ordinary non-blocking lock-contention errors on POSIX/Windows."""
    return (
        exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}
        or getattr(exc, "winerror", None) == 33
    )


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
            if sys.platform == "win32":
                import msvcrt

                mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
                msvcrt.locking(stream.fileno(), mode, 1)
            else:
                import fcntl

                flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
                fcntl.flock(stream.fileno(), flags)
        except OSError as exc:
            if not blocking and _lock_is_busy(exc):
                raise LauncherBusy("Another demo launcher command is already running.") from exc
            raise RuntimeError("Could not acquire the demo launcher lock.") from exc
        locked = True
        yield
    finally:
        if locked:
            stream.seek(0)
            if sys.platform == "win32":
                import msvcrt

                with suppress(OSError):
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        stream.close()


def _windows_startup_info() -> Any | None:
    """Create a hidden private console so services outlive the launcher's console."""
    if sys.platform != "win32":
        return None
    startupinfo_factory = getattr(subprocess, "STARTUPINFO", None)
    if startupinfo_factory is None:
        raise RuntimeError("Windows STARTUPINFO support is unavailable.")
    startupinfo = startupinfo_factory()
    startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
    startupinfo.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
    return startupinfo


def spawn(name: str, args: list[str], cwd: Path, env: dict[str, str], root: Path) -> dict[str, Any]:
    """Launch with logs and a verifiable process identity."""
    creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if sys.platform == "win32" else 0
    startupinfo = _windows_startup_info()
    with (root / "logs" / f"{name}.log").open("ab") as log:
        process = subprocess.Popen(
            args,
            cwd=cwd,
            env=env,
            stdout=log,
            stderr=log,
            creationflags=creationflags,
            startupinfo=startupinfo,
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


_WINDOWS_BREAK_HELPER = r"""
import ctypes
import sys
import time
from ctypes import wintypes

pid = int(sys.argv[1])
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.AttachConsole.argtypes = [wintypes.DWORD]
kernel.AttachConsole.restype = wintypes.BOOL
kernel.FreeConsole.restype = wintypes.BOOL
kernel.GenerateConsoleCtrlEvent.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel.GenerateConsoleCtrlEvent.restype = wintypes.BOOL
HANDLER = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
kernel.SetConsoleCtrlHandler.argtypes = [HANDLER, wintypes.BOOL]
kernel.SetConsoleCtrlHandler.restype = wintypes.BOOL

if not kernel.AttachConsole(pid):
    raise SystemExit(2)

@HANDLER
def ignore_break(_ctrl_type):
    return True

if not kernel.SetConsoleCtrlHandler(ignore_break, True):
    kernel.FreeConsole()
    raise SystemExit(3)
try:
    if not kernel.GenerateConsoleCtrlEvent(1, 0):
        raise SystemExit(4)
    time.sleep(0.1)
finally:
    kernel.SetConsoleCtrlHandler(ignore_break, False)
    kernel.FreeConsole()
"""


def _graceful_windows_stop(pid: int) -> bool:
    """Send CTRL_BREAK from a helper temporarily attached to the service's private console."""
    if getattr(signal, "CTRL_BREAK_EVENT", None) is None:
        return False
    try:
        result = subprocess.run(
            [sys.executable, "-c", _WINDOWS_BREAK_HELPER, str(pid)],
            capture_output=True,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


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
