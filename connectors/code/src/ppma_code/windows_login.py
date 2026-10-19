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


def run_command(argv: Sequence[str]) -> int:
    """Run one Task Scheduler command without forwarding its output to the connector log."""
    return subprocess.run(list(argv), check=False, capture_output=True).returncode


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
    """Whether this user's connector task is registered."""
    return run(["schtasks.exe", "/Query", "/TN", TASK_NAME]) == 0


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
        raise LoginError("Task Scheduler could not register the Git and GitHub connector")
    if run(["schtasks.exe", "/Run", "/TN", TASK_NAME]) != 0:
        raise LoginError("Task Scheduler could not start the Git and GitHub connector")
    return Path(TASK_NAME)


def turn_off(*, run: Runner = run_command) -> bool:
    """Stop and remove only this connector's scheduled task."""
    if not installed(run):
        return False
    run(["schtasks.exe", "/End", "/TN", TASK_NAME])
    if run(["schtasks.exe", "/Delete", "/TN", TASK_NAME, "/F"]) != 0:
        raise LoginError("Task Scheduler could not remove the Git and GitHub connector")
    return True
