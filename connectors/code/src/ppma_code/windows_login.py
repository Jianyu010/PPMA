"""Windows per-user Scheduled Task for the Git and GitHub connector (#851)."""

import csv
import ctypes
import getpass
import json
import os
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from ppma_bridge.sdk.files import write_private
from ppma_bridge.sdk.login import LoginAgent, LoginError
from ppma_bridge.sdk.paths import app_data_dir

Runner = Callable[[Sequence[str]], int]
TASK_NAME = f"PPMA Git and GitHub - {getpass.getuser()}"
RUN_KEY = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "PPMA Git and GitHub"
PROCESS_RECORD = "login-process.json"


class _FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]


def run_command(argv: Sequence[str]) -> int:
    """Run one Task Scheduler command without forwarding its output to the connector log."""
    try:
        return subprocess.run(list(argv), check=False, capture_output=True).returncode
    except OSError:
        # A stripped-down Windows image may not expose schtasks.exe or reg.exe. The caller can
        # then choose the available per-user fallback or report that neither startup path works.
        return 127


def current_sid() -> str:
    """Read the current user's SID for an interactive, least-privilege task."""
    try:
        result = subprocess.run(
            ["whoami.exe", "/user", "/fo", "csv", "/nh"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise LoginError(f"could not read the current Windows user SID ({exc})") from exc
    if result.returncode == 0:
        for row in csv.reader(result.stdout.splitlines()):
            if len(row) >= 2 and row[-1].startswith("S-1-"):
                return row[-1]
    raise LoginError("could not read the current Windows user SID")


def task_xml(loginagent: LoginAgent, sid: str) -> bytes:
    """Create an interactive task with bounded restart-on-failure behavior."""
    command, *arguments = loginagent.arguments
    root = ET.Element(
        "Task",
        {"version": "1.4", "xmlns": "http://schemas.microsoft.com/windows/2004/02/mit/task"},
    )
    registration = ET.SubElement(root, "RegistrationInfo")
    ET.SubElement(registration, "Description").text = "PPMA Git and GitHub connector"
    triggers = ET.SubElement(root, "Triggers")
    trigger = ET.SubElement(triggers, "LogonTrigger")
    ET.SubElement(trigger, "Enabled").text = "true"
    principals = ET.SubElement(root, "Principals")
    principal = ET.SubElement(principals, "Principal", {"id": "Author"})
    ET.SubElement(principal, "UserId").text = sid
    ET.SubElement(principal, "LogonType").text = "InteractiveToken"
    ET.SubElement(principal, "RunLevel").text = "LeastPrivilege"
    settings = ET.SubElement(root, "Settings")
    ET.SubElement(settings, "MultipleInstancesPolicy").text = "IgnoreNew"
    ET.SubElement(settings, "StartWhenAvailable").text = "true"
    ET.SubElement(settings, "ExecutionTimeLimit").text = "PT0S"
    ET.SubElement(settings, "DisallowStartIfOnBatteries").text = "false"
    ET.SubElement(settings, "StopIfGoingOnBatteries").text = "false"
    restart = ET.SubElement(settings, "RestartOnFailure")
    ET.SubElement(restart, "Interval").text = "PT1M"
    ET.SubElement(restart, "Count").text = "3"
    actions = ET.SubElement(root, "Actions", {"Context": "Author"})
    execute = ET.SubElement(actions, "Exec")
    ET.SubElement(execute, "Command").text = command
    ET.SubElement(execute, "Arguments").text = subprocess.list2cmdline(arguments)
    ET.SubElement(execute, "WorkingDirectory").text = str(Path(command).parent)
    return bytes(ET.tostring(root, encoding="utf-16", xml_declaration=True))


def installed(run: Runner = run_command) -> bool:
    """Whether this user's connector task or Run-key fallback is registered."""
    if run(["schtasks.exe", "/Query", "/TN", TASK_NAME]) == 0:
        return True
    return run(["reg.exe", "query", RUN_KEY, "/v", RUN_VALUE]) == 0


def _start_now(loginagent: LoginAgent) -> None:
    """Start and record the current-user fallback without opening a console window."""
    record_path = _record_path()
    _stop_tracked(record_path)
    arguments = (*loginagent.arguments, "--login-fallback")
    process = subprocess.Popen(
        arguments,
        cwd=str(Path(loginagent.arguments[0]).parent),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        close_fds=True,
    )
    identity = _process_identity(process.pid)
    if identity is None:
        process.terminate()
        raise OSError("could not inspect the started connector process")
    try:
        write_private(
            record_path, {"pid": process.pid, "created": identity[0], "image": identity[1]}
        )
    except OSError:
        process.terminate()
        raise


def record_current_process() -> None:
    """Record a Run-key child so later refresh/off commands can stop this exact process.

    The record always lives in the default ``code`` data directory, never in the connector's own
    ``--data-dir``, so ``turn_off`` and ``turn_on`` find it whichever data directory the
    fallback connector runs with.
    """
    identity = _process_identity(os.getpid())
    if identity is None:
        raise LoginError("could not inspect the connector process started at login")
    write_private(
        _record_path(), {"pid": os.getpid(), "created": identity[0], "image": identity[1]}
    )


def _record_path() -> Path:
    """The well-known record location: the default ``code`` data directory."""
    return app_data_dir("code").expanduser() / PROCESS_RECORD


def _process_identity(
    pid: int, *, terminate_if_matches: dict[str, Any] | None = None
) -> tuple[int, str] | None:
    """Inspect a process and terminate only when its creation time and image still match."""
    kernel32 = ctypes.__dict__["WinDLL"]("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
    kernel32.GetProcessTimes.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
    ]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    query = 0x1000
    synchronize = 0x00100000  # the waits below need SYNCHRONIZE, or they fail as silent no-ops
    terminate = 0x0001
    stop = terminate_if_matches is not None
    handle = kernel32.OpenProcess(query | (synchronize | terminate if stop else 0), False, pid)
    if not handle:
        return None
    try:
        created, exited, kernel, user = _FileTime(), _FileTime(), _FileTime(), _FileTime()
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            return None
        creation = (created.high << 32) | created.low
        record = terminate_if_matches
        image_buffer = ctypes.create_unicode_buffer(32768)
        image_size = ctypes.c_uint32(len(image_buffer))
        if record is None:
            if not kernel32.QueryFullProcessImageNameW(
                handle, 0, image_buffer, ctypes.byref(image_size)
            ):
                return None
            return creation, image_buffer.value
        # An exited process no longer reports its image name; the wait tells exited from live,
        # and the record then names the process instead.
        already_exited = kernel32.WaitForSingleObject(handle, 0) == 0  # WAIT_OBJECT_0: exited
        if kernel32.QueryFullProcessImageNameW(handle, 0, image_buffer, ctypes.byref(image_size)):
            image = image_buffer.value
        elif already_exited:
            image = str(record.get("image", ""))
        else:
            return None
        if creation != record.get("created") or not _same_path(image, str(record.get("image", ""))):
            return creation, image
        if not already_exited:
            if not kernel32.TerminateProcess(handle, 1):
                raise OSError(
                    ctypes.__dict__["get_last_error"](), "could not stop the connector process"
                )
            # Wait the exit out, so the next connector starts with the old port already free.
            kernel32.WaitForSingleObject(handle, 5000)
        return creation, image
    finally:
        kernel32.CloseHandle(handle)


def _same_path(left: str, right: str) -> bool:
    return str(Path(left).resolve()).casefold() == str(Path(right).resolve()).casefold()


def _stop_tracked(record_path: Path) -> bool:
    """Stop the tracked fallback only if the PID still identifies the same process.

    A termination attempt that fails raises OSError and keeps the record, so no second connector
    is started beside a live one and a later command can retry the stop.
    """
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        record_path.unlink(missing_ok=True)
        return False
    pid = record.get("pid") if isinstance(record, dict) else None
    if not isinstance(pid, int) or pid < 1:
        record_path.unlink(missing_ok=True)
        return False
    identity = _process_identity(pid, terminate_if_matches=record)
    record_path.unlink(missing_ok=True)
    try:
        return (
            identity is not None
            and identity[0] == record.get("created")
            and _same_path(identity[1], str(record.get("image", "")))
        )
    except (OSError, ValueError):
        return False


def _register_run_key(loginagent: LoginAgent, run: Runner) -> Path:
    """Use the current user's Run key when Task Scheduler denies per-user registration."""
    command = subprocess.list2cmdline((*loginagent.arguments, "--login-fallback"))
    if run(["reg.exe", "add", RUN_KEY, "/v", RUN_VALUE, "/t", "REG_SZ", "/d", command, "/f"]) != 0:
        raise LoginError(
            "Task Scheduler denied startup registration, and the current-user startup fallback "
            "could not be saved"
        )
    try:
        _start_now(loginagent)
    except OSError as exc:
        run(["reg.exe", "delete", RUN_KEY, "/v", RUN_VALUE, "/f"])
        raise LoginError(f"the connector could not be started ({type(exc).__name__})") from exc
    return Path(RUN_KEY) / RUN_VALUE


def turn_on(loginagent: LoginAgent, *, run: Runner = run_command, sid: str | None = None) -> Path:
    """Register or replace the user task, then start it immediately."""
    try:
        _stop_tracked(_record_path())
    except OSError as exc:
        raise LoginError(f"the previous connector process could not be stopped ({exc})") from exc
    if installed(run):
        run(["schtasks.exe", "/End", "/TN", TASK_NAME])
    task_file: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as handle:
            task_file = Path(handle.name)
            handle.write(task_xml(loginagent, sid or current_sid()))
        created = run(["schtasks.exe", "/Create", "/TN", TASK_NAME, "/XML", str(task_file), "/F"])
    finally:
        if task_file is not None:
            task_file.unlink(missing_ok=True)
    if created != 0:
        # A stale task from an earlier registration must not start a second connector next to
        # the Run key at the next logon, so remove it before falling back.
        run(["schtasks.exe", "/Delete", "/TN", TASK_NAME, "/F"])
        return _register_run_key(loginagent, run)
    if run(["schtasks.exe", "/Run", "/TN", TASK_NAME]) != 0:
        run(["schtasks.exe", "/Delete", "/TN", TASK_NAME, "/F"])
        return _register_run_key(loginagent, run)
    if (
        run(["reg.exe", "query", RUN_KEY, "/v", RUN_VALUE]) == 0
        and run(["reg.exe", "delete", RUN_KEY, "/v", RUN_VALUE, "/f"]) != 0
    ):
        raise LoginError("The old current-user startup fallback could not be removed")
    return Path(TASK_NAME)


def turn_off(*, run: Runner = run_command) -> bool:
    """Stop and remove only this connector's scheduled task."""
    removed = False
    if run(["schtasks.exe", "/Query", "/TN", TASK_NAME]) == 0:
        run(["schtasks.exe", "/End", "/TN", TASK_NAME])
        if run(["schtasks.exe", "/Delete", "/TN", TASK_NAME, "/F"]) != 0:
            raise LoginError("Task Scheduler could not remove the Git and GitHub connector")
        removed = True
    if run(["reg.exe", "query", RUN_KEY, "/v", RUN_VALUE]) == 0:
        try:
            _stop_tracked(_record_path())
        except OSError as exc:
            raise LoginError(f"the connector process could not be stopped ({exc})") from exc
        if run(["reg.exe", "delete", RUN_KEY, "/v", RUN_VALUE, "/f"]) != 0:
            raise LoginError("The current-user startup fallback could not be removed")
        removed = True
    return removed
