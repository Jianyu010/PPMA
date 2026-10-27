"""How a connector shows PPMA to the person on this Mac (#548, #549, #430, #614, #621).

Every connector notifies and asks the same way: the :class:`Asker` protocol, with one notification
and three question shapes. There are three askers:

- :class:`DesktopAsker` hands the notification or question to the PPMA desktop app (ADR-0038), so
  it is PPMA's own: a notification is PPMA's, and clicking it opens PPMA; a question gets a PPMA
  window whose title says what kind of thing it is, whose body holds the whole text (scrolling),
  a *Why?* that shows PPMA's explanation, and one button per choice that says, on hover, what it
  does. When the desktop app is not running, it falls back to :class:`MacAsker`.
- :class:`MacAsker` runs ``/usr/bin/osascript`` with the AppleScript on argv and every value passed
  as an ``on run argv`` argument, so no value is ever interpolated into the script text (no quoting
  bugs, no injection). macOS shows its notifications as Script Editor's, so it is the fallback.
- :class:`NullAsker` is used with ``--no-dialogs``, and off macOS when the desktop app is not
  running: notifications are logged and every question is left unanswered.

:func:`default_asker` picks them (#1607): the desktop app on every OS, then macOS's dialogs on a
Mac or nothing elsewhere.

A question returns the chosen label (or typed text), the marker :data:`LATER` when the person
chose *Ask me later* (keep it pending and show it again after :data:`LATER_SECONDS`;
:class:`Snooze` keeps that), ``None`` when the person closed or dismissed it (the desktop
window's close mark, Escape or close button: ``dismissed``, ADR-0038 Amendment 3), or raises
:class:`NoAnswer` when it timed out or could not be shown, so a caller never mistakes silence
for a refusal. Tests use a ``FakeAsker``; none of this touches the network beyond loopback.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import sys
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx

LOG = logging.getLogger("ppma_bridge.sdk.dialogs")

Kind = Literal["decision", "question", "update", "attention"]
"""What a window or notification is: a decision to make, a question to answer, news, a warning."""

KIND_TITLES: dict[str, str] = {
    "decision": "PPMA needs your decision",
    "question": "PPMA has a question",
    "update": "PPMA update",
    "attention": "PPMA: needs your attention",
}
"""The window title for each kind: short enough never to be cropped (#621)."""

LATER_LABEL = "Ask me later"
"""The button that puts a question off."""

LATER_LABELS = (LATER_LABEL, "Not now", "Ask again later")
"""Its wordings, first free one used: a real choice may already be worded like the first."""

LATER = "\x00ppma:later"
"""What a question returns when it was put off: a marker no label or typed answer can equal, so a
real choice worded "Ask me later" is still an answer."""
"""A choice every question offers: close it for now; it is shown again later (silence)."""

LATER_EFFECT = "Nothing happens now. You are asked again in 10 minutes, until the request runs out."

LATER_SECONDS = 600.0
"""How long *Ask me later* puts a question off."""


class Snooze:
    """Questions put off with *Ask me later*, and when each may be shown again."""

    def __init__(self, seconds: float = LATER_SECONDS) -> None:
        self._seconds = seconds
        self._until: dict[str, float] = {}

    def later(self, key: str, now: float) -> None:
        """Put ``key`` off until ``now`` plus the snooze."""
        self._until[key] = now + self._seconds

    def due(self, key: str, now: float) -> bool:
        """Whether ``key`` may be shown at ``now`` (never put off, or its time has come)."""
        return self._until.get(key, now) <= now

    def keep(self, keys: set[str]) -> None:
        """Forget every key not in ``keys`` (settled questions)."""
        self._until = {k: v for k, v in self._until.items() if k in keys}


@dataclass(frozen=True)
class Choice:
    """One answer the person can give, and what giving it does (shown on hover, #621)."""

    label: str
    effect: str = ""


@dataclass(frozen=True)
class Why:
    """Where a question came from: enough for the desktop app to fetch PPMA's explanation."""

    space: str | None = None
    decision_id: str | None = None
    rationale: str | None = None


ALLOW = "Allow"
DONT_ALLOW = "Don't allow"


@dataclass(frozen=True)
class Confirm:
    """An asked command as a question: the whole matter, its details, its choices and why."""

    heading: str
    prompt: str
    choices: tuple[Choice, ...]
    why: Why


def confirm_question(
    description: str,
    args: Mapping[str, Any],
    *,
    rationale: str | None = None,
    decision_id: str | None = None,
    space: str | None = None,
) -> Confirm:
    """How an app asks before it runs a command PPMA sent (its execution policy said "ask")."""
    action = description.strip().rstrip(".") or "do something"
    return Confirm(
        heading=f"PPMA wants to: {action}",
        prompt="\n".join(f"{key}: {value}" for key, value in args.items()),
        choices=(
            Choice(ALLOW, f"PPMA does it now: {action}."),
            Choice(DONT_ALLOW, "Nothing changes. PPMA is told you said no and does not do it."),
        ),
        why=Why(space=space, decision_id=decision_id, rationale=rationale),
    )


def severity_kind(severity: str | None) -> Kind:
    """``ui.notify``'s severity as a kind: ``info`` is an update, anything else needs attention."""
    return "update" if severity in (None, "", "info") else "attention"


class NoAnswer(Exception):
    """The question timed out or could not be shown: nobody answered, nobody refused."""


class Asker(Protocol):
    """One notification and three question shapes.

    ``heading`` is the whole matter (never cropped: it is shown in the body, not the title bar);
    ``prompt`` the details. A question returns the answer, or ``None`` when the person closed it;
    it raises :class:`NoAnswer` when it timed out or cannot be shown here. A notification's
    ``ref`` is the command id it is for: the PPMA feed lists that command too, so the desktop
    app shows one notification per ``ref`` (#738).
    """

    async def notify(
        self,
        title: str,
        body: str,
        *,
        kind: Kind = "update",
        app: str | None = None,
        ref: str | None = None,
    ) -> None: ...

    async def choose(
        self,
        heading: str,
        prompt: str,
        choices: Sequence[Choice],
        timeout_s: float,
        *,
        kind: Kind = "decision",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None: ...

    async def text(
        self,
        heading: str,
        prompt: str,
        timeout_s: float,
        *,
        kind: Kind = "question",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None: ...

    async def pick(
        self,
        heading: str,
        prompt: str,
        choices: Sequence[Choice],
        timeout_s: float,
        *,
        kind: Kind = "question",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None: ...


# ------------------------------------------------------------------------------ the desktop app

DESKTOP_DISCOVERY_ENV = "PPMA_DESKTOP_NOTICES"
"""Overrides where the desktop app's notices file is (tests only)."""

DEFAULT_DESKTOP_DISCOVERY = Path("~/.local/share/ppma-desktop/notices.json")
"""Written by the desktop app while it runs (``0600``): its loopback port and a bearer token."""

_ANSWER_OVERHEAD = 5.0
"""Seconds past a question's own timeout before the request to the desktop app gives up."""


def desktop_discovery(env: Mapping[str, str] | None = None) -> Path:
    """Where the running desktop app says how to reach it."""
    values = os.environ if env is None else env
    return Path(values.get(DESKTOP_DISCOVERY_ENV) or DEFAULT_DESKTOP_DISCOVERY).expanduser()


class DesktopAsker:
    """Show notifications and questions in the PPMA desktop app; fall back when it isn't there.

    The app is looked up on every call (it may start or quit while the connector runs). Any
    failure to reach it (no file, refused, a non-2xx answer) uses ``fallback`` for that call.
    """

    def __init__(
        self,
        fallback: Asker,
        *,
        discovery: Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._fallback = fallback
        self._discovery = discovery or desktop_discovery()
        self._transport = transport

    async def notify(
        self,
        title: str,
        body: str,
        *,
        kind: Kind = "update",
        app: str | None = None,
        ref: str | None = None,
    ) -> None:
        """A PPMA notification; clicking it opens PPMA."""
        notice = {"title": title, "body": body, "kind": kind, "app": app}
        sent = await self._post("/v1/notify", notice | ({"ref": ref} if ref else {}), 10.0)
        if sent is None:
            await self._fallback.notify(title, body, kind=kind, app=app, ref=ref)

    async def choose(
        self,
        heading: str,
        prompt: str,
        choices: Sequence[Choice],
        timeout_s: float,
        *,
        kind: Kind = "decision",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None:
        """A PPMA window with one button per choice."""
        return await self._ask(heading, prompt, choices, False, timeout_s, kind, why, app)

    async def text(
        self,
        heading: str,
        prompt: str,
        timeout_s: float,
        *,
        kind: Kind = "question",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None:
        """A PPMA window with a text field."""
        return await self._ask(heading, prompt, [], True, timeout_s, kind, why, app)

    async def pick(
        self,
        heading: str,
        prompt: str,
        choices: Sequence[Choice],
        timeout_s: float,
        *,
        kind: Kind = "question",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None:
        """Any number of choices: the PPMA window shows them all as buttons."""
        return await self._ask(heading, prompt, choices, False, timeout_s, kind, why, app)

    async def _ask(
        self,
        heading: str,
        prompt: str,
        choices: Sequence[Choice],
        free_text: bool,
        timeout_s: float,
        kind: Kind,
        why: Why | None,
        app: str | None,
    ) -> str | None:
        later = _later_label(choices)
        body = {
            "kind": kind,
            "heading": heading,
            "prompt": prompt,
            "choices": [asdict(choice) for choice in choices],
            "free_text": free_text,
            "later": asdict(Choice(later, LATER_EFFECT)) if later else None,
            "why": asdict(why) if why is not None else None,
            "app": app,
            "timeout_s": max(1, math.ceil(timeout_s)),
        }
        answer = await self._post("/v1/ask", body, max(timeout_s, 1.0) + _ANSWER_OVERHEAD)
        if answer is None:
            if free_text:
                return await self._fallback.text(
                    heading, prompt, timeout_s, kind=kind, why=why, app=app
                )
            if len(choices) <= 3:
                return await self._fallback.choose(
                    heading, prompt, choices, timeout_s, kind=kind, why=why, app=app
                )
            return await self._fallback.pick(
                heading, prompt, choices, timeout_s, kind=kind, why=why, app=app
            )
        status = answer.get("status")
        if status == "answered" and isinstance(answer.get("answer"), str):
            return str(answer["answer"])
        if status == "later":
            return LATER
        if status == "timeout":
            raise NoAnswer("the question timed out")
        return None  # closed, or dismissed by the person (#1043)

    async def _post(
        self, path: str, body: dict[str, Any], timeout_s: float
    ) -> dict[str, Any] | None:
        """POST to the desktop app; ``None`` when it cannot be reached or refuses."""
        try:
            found = json.loads(self._discovery.read_text(encoding="utf-8"))
            port, token = int(found["port"]), str(found["token"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        try:
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}",
                transport=self._transport,
                timeout=httpx.Timeout(timeout_s, connect=2.0),
                trust_env=False,
            ) as client:
                response = await client.post(
                    path, json=body, headers={"Authorization": f"Bearer {token}"}
                )
        except httpx.HTTPError:
            LOG.info("The PPMA desktop app did not answer; using the fallback.")
            return None
        if response.status_code // 100 != 2:
            LOG.warning("The PPMA desktop app refused %s (%s).", path, response.status_code)
            return None
        try:
            parsed = response.json()
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}


# ----------------------------------------------------------------------------- macOS osascript

OSASCRIPT = "/usr/bin/osascript"
"""The macOS dialog driver; values travel as argv, never inside the script."""

GAVE_UP = 1001
"""The AppleScript error number a dialog raises when it gave up (timed out)."""

USER_CANCELED = -128
"""The AppleScript error number of a dialog the person closed (Cancel, Esc)."""

NOTIFY_TIMEOUT = 10.0
"""Seconds a notification's ``osascript`` may run before it is killed."""

_GIVE_UP_OVERHEAD = 5.0
"""Seconds past a dialog's own ``giving up after`` before the process is killed anyway."""

NOTIFY_SCRIPT = """on run argv
  set theTitle to item 1 of argv
  set theBody to item 2 of argv
  display notification theBody with title theTitle
end run"""

NOTIFY_SUBTITLE_SCRIPT = """on run argv
  set theTitle to item 1 of argv
  set theBody to item 2 of argv
  display notification theBody with title theTitle subtitle (item 3 of argv)
end run"""

CHOOSE_SCRIPT = """on run argv
  set theTitle to item 1 of argv
  set thePrompt to item 2 of argv
  set theSeconds to (item 3 of argv) as integer
  set theButtons to {}
  repeat with i from 4 to (count of argv)
    set end of theButtons to item i of argv
  end repeat
  set theResult to display dialog thePrompt with title theTitle buttons theButtons ¬
    default button 1 giving up after theSeconds
  if gave up of theResult then error "gave up" number 1001
  return button returned of theResult
end run"""

TEXT_SCRIPT = """on run argv
  set theTitle to item 1 of argv
  set thePrompt to item 2 of argv
  set theSeconds to (item 3 of argv) as integer
  set theResult to display dialog thePrompt with title theTitle default answer "" ¬
    giving up after theSeconds
  if gave up of theResult then error "gave up" number 1001
  return text returned of theResult
end run"""

PICK_SCRIPT = """on run argv
  set theTitle to item 1 of argv
  set thePrompt to item 2 of argv
  set theOptions to {}
  repeat with i from 3 to (count of argv)
    set end of theOptions to item i of argv
  end repeat
  set theResult to choose from list theOptions with title theTitle with prompt thePrompt
  if theResult is false then error "User canceled." number -128
  return item 1 of theResult
end run"""

MAX_BUTTONS = 3
"""``display dialog`` shows at most three buttons."""


def dialog_text(heading: str, prompt: str, why: Why | None = None) -> str:
    """The dialog's body: the whole heading first (the title bar crops), then details and why."""
    parts = [heading.strip(), prompt.strip()]
    if why is not None and why.rationale:
        parts.append(f"Why: {why.rationale.strip()}")
    return "\n\n".join(part for part in parts if part)


class MacAsker:
    """Ask through macOS's own dialogs, driven by ``osascript`` with values as argv.

    The window title is the kind (short, never cropped); the heading leads the body (#621).
    """

    def notify_argv(self, title: str, body: str, kind: Kind = "update") -> list[str]:
        """The argv for a notification; only a notification that needs attention has a subtitle."""
        if kind == "attention":
            return [OSASCRIPT, "-e", NOTIFY_SUBTITLE_SCRIPT, title, body, "Needs your attention"]
        return [OSASCRIPT, "-e", NOTIFY_SCRIPT, title, body]

    def choose_argv(
        self, title: str, prompt: str, buttons: Sequence[str], timeout_s: float
    ) -> list[str]:
        """The argv for a buttons dialog; each button is a separate argument."""
        seconds = max(1, math.ceil(timeout_s))
        return [OSASCRIPT, "-e", CHOOSE_SCRIPT, title, prompt, str(seconds), *buttons]

    def text_argv(self, title: str, prompt: str, timeout_s: float) -> list[str]:
        """The argv for a free-text dialog (``default answer ""``)."""
        seconds = max(1, math.ceil(timeout_s))
        return [OSASCRIPT, "-e", TEXT_SCRIPT, title, prompt, str(seconds)]

    def pick_argv(self, title: str, prompt: str, options: Sequence[str]) -> list[str]:
        """The argv for a ``choose from list`` dialog; each option is a separate argument."""
        return [OSASCRIPT, "-e", PICK_SCRIPT, title, prompt, *options]

    async def notify(
        self,
        title: str,
        body: str,
        *,
        kind: Kind = "update",
        app: str | None = None,
        ref: str | None = None,
    ) -> None:
        """Show a notification; never blocks the connector on it."""
        await self._spawn(self.notify_argv(title, body, kind), timeout_s=NOTIFY_TIMEOUT)

    async def choose(
        self,
        heading: str,
        prompt: str,
        choices: Sequence[Choice],
        timeout_s: float,
        *,
        kind: Kind = "decision",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None:
        """Show a buttons dialog; ``None`` when closed before choosing.

        *Ask me later* is always offered: as the third button when there is room, else the
        choices go to a list dialog with it as the last option.
        """
        labels = [choice.label for choice in choices]
        if len(labels) >= MAX_BUTTONS:
            return await self.pick(heading, prompt, choices, timeout_s, kind=kind, why=why)
        later = _later_label(choices)
        argv = self.choose_argv(
            KIND_TITLES[kind],
            dialog_text(heading, prompt, why),
            [*labels, later] if later else labels,
            timeout_s,
        )
        return _put_off(await self._run(argv, timeout_s), later)

    async def text(
        self,
        heading: str,
        prompt: str,
        timeout_s: float,
        *,
        kind: Kind = "question",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None:
        """Show a free-text dialog; ``None`` when closed before answering."""
        argv = self.text_argv(KIND_TITLES[kind], dialog_text(heading, prompt, why), timeout_s)
        return await self._run(argv, timeout_s)

    async def pick(
        self,
        heading: str,
        prompt: str,
        choices: Sequence[Choice],
        timeout_s: float,
        *,
        kind: Kind = "question",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None:
        """Show a ``choose from list`` dialog, *Ask me later* last; ``None`` when closed."""
        later = _later_label(choices)
        labels = [c.label for c in choices]
        argv = self.pick_argv(
            KIND_TITLES[kind],
            dialog_text(heading, prompt, why),
            [*labels, later] if later else labels,
        )
        return _put_off(await self._run(argv, timeout_s), later)

    async def _run(self, argv: list[str], timeout_s: float) -> str | None:
        """Run a dialog, read the answer.

        ``None`` only when the person closed it (error -128); :class:`NoAnswer` when it gave up,
        could not be shown or failed otherwise, so a failure is never taken for a dismissal.
        """
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            LOG.error("Could not start %s", argv[0], exc_info=True)
            raise NoAnswer("the dialog could not be shown") from exc
        try:
            out, err = await asyncio.wait_for(
                process.communicate(), timeout=max(timeout_s, 0.1) + _GIVE_UP_OVERHEAD
            )
        except TimeoutError:
            _kill(process)
            await process.communicate()
            raise NoAnswer("the dialog timed out") from None
        except asyncio.CancelledError:
            # Shutting down with a dialog open: close it rather than leave it on screen.
            _kill(process)
            await process.wait()
            raise
        if process.returncode != 0:
            if f"({GAVE_UP})".encode() in err:
                raise NoAnswer("the dialog timed out")
            if f"({USER_CANCELED})".encode() in err:
                return None
            LOG.error("A dialog could not be shown: %s", err.decode("utf-8", "replace").strip())
            raise NoAnswer("the dialog could not be shown")
        return out.decode("utf-8", "replace").strip()

    async def _spawn(self, argv: list[str], timeout_s: float | None) -> None:
        """Fire off a script that needs no answer (a notification)."""
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            LOG.error("Could not start %s", argv[0], exc_info=True)
            return
        try:
            if timeout_s is None:
                await process.wait()
            else:
                await asyncio.wait_for(process.wait(), timeout=timeout_s)
        except TimeoutError:
            _kill(process)
        except asyncio.CancelledError:
            _kill(process)
            await process.wait()
            raise


class NullAsker:
    """Off macOS or with ``--no-dialogs``: log notifications; no question can be shown."""

    async def notify(
        self,
        title: str,
        body: str,
        *,
        kind: Kind = "update",
        app: str | None = None,
        ref: str | None = None,
    ) -> None:
        """Log a notification that would have been shown."""
        LOG.info("Notification (%s): %s — %s", kind, title, body)

    async def choose(
        self,
        heading: str,
        prompt: str,
        choices: Sequence[Choice],
        timeout_s: float,
        *,
        kind: Kind = "decision",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None:
        """Show no buttons dialog: nobody can answer here."""
        raise NoAnswer("no dialogs here")

    async def text(
        self,
        heading: str,
        prompt: str,
        timeout_s: float,
        *,
        kind: Kind = "question",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None:
        """Show no free-text dialog: nobody can answer here."""
        raise NoAnswer("no dialogs here")

    async def pick(
        self,
        heading: str,
        prompt: str,
        choices: Sequence[Choice],
        timeout_s: float,
        *,
        kind: Kind = "question",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None:
        """Show no list dialog: nobody can answer here."""
        raise NoAnswer("no dialogs here")


def _later_label(choices: Sequence[Choice]) -> str | None:
    """The *Ask me later* button's label: the first wording no real choice has, else ``None``."""
    taken = {c.label for c in choices}
    return next((label for label in LATER_LABELS if label not in taken), None)


def _put_off(answer: str | None, later: str | None) -> str | None:
    """The :data:`LATER` marker for the *Ask me later* button; any other answer as it is."""
    return LATER if later is not None and answer == later else answer


def mac_asker() -> Asker:
    """The asker a connector uses on macOS: the desktop app, else macOS's own dialogs."""
    return DesktopAsker(MacAsker())


def default_asker(*, no_dialogs: bool = False, platform: str | None = None) -> Asker:
    """The asker every connector uses: the PPMA desktop app on any OS (#1607).

    The desktop app's question window runs wherever the app does (Windows too), so a connector
    asks it first everywhere. When it is not running, macOS falls back to its own dialogs and
    every other OS shows nothing (:class:`NullAsker`). ``--no-dialogs`` shows nothing anywhere.
    """
    if no_dialogs:
        return NullAsker()
    on = sys.platform if platform is None else platform
    return mac_asker() if on == "darwin" else DesktopAsker(NullAsker())


def _kill(process: asyncio.subprocess.Process) -> None:
    """Kill a dialog process, tolerating one that already exited."""
    with suppress(ProcessLookupError):
        process.kill()
