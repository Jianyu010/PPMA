"""Windows per-user Scheduled Task for the Git and GitHub connector (#851)."""

import csv
import getpass
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from pathlib import Path

from ppma_bridge.sdk.login import LoginAgent, LoginError

Runner = Callable[[Sequence[str]], int]
TASK_NAME = f"PPMA Git and GitHub - {getpass.getuser()}"
RUN_KEY = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "PPMA Git and GitHub"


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
    """Start the current-user fallback without opening a console window."""
    subprocess.Popen(
        loginagent.arguments,
        cwd=str(Path(loginagent.arguments[0]).parent),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        close_fds=True,
    )


def _register_run_key(loginagent: LoginAgent, run: Runner) -> Path:
    """Use the current user's Run key when Task Scheduler denies per-user registration."""
    command = subprocess.list2cmdline(loginagent.arguments)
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
        return _register_run_key(loginagent, run)
    if run(["schtasks.exe", "/Run", "/TN", TASK_NAME]) != 0:
        run(["schtasks.exe", "/Delete", "/TN", TASK_NAME, "/F"])
        return _register_run_key(loginagent, run)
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
        if run(["reg.exe", "delete", RUN_KEY, "/v", RUN_VALUE, "/f"]) != 0:
            raise LoginError("The current-user startup fallback could not be removed")
        removed = True
    return removed
