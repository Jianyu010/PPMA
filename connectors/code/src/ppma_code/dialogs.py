"""Asking the user: macOS dialogs when they exist, silence otherwise (PPMA#430, ADR-0006).

Every value that reaches ``osascript`` travels as an ``on run argv`` argument, never interpolated
into the script text: no quoting bugs and no injection. On a machine that is not a Mac, or with
``--no-dialogs``, :class:`NullAsker` logs a notify and answers every question with ``None``, so a
command below its threshold stays pending until the SDK expires it.
"""

import asyncio
import logging
from contextlib import suppress
from typing import Protocol

logger = logging.getLogger(__name__)

OSASCRIPT = "/usr/bin/osascript"

_NOTIFY = (
    "on run argv\n"
    "  display notification (item 2 of argv) with title (item 1 of argv) "
    "subtitle (item 3 of argv)\n"
    "end run"
)
_CHOOSE = (
    "on run argv\n"
    "  set dialog to display dialog (item 2 of argv) with title (item 1 of argv) "
    "buttons (items 4 thru -1 of argv) default button 1 giving up after (item 3 of argv)\n"
    '  if gave up of dialog then return ""\n'
    "  return button returned of dialog\n"
    "end run"
)
_TEXT = (
    "on run argv\n"
    "  set dialog to display dialog (item 2 of argv) with title (item 1 of argv) "
    'default answer "" giving up after (item 3 of argv)\n'
    '  if gave up of dialog then return ""\n'
    "  return text returned of dialog\n"
    "end run"
)
_PICK = (
    "on run argv\n"
    "  set choice to choose from list (items 3 thru -1 of argv) with title (item 1 of argv) "
    "with prompt (item 2 of argv)\n"
    '  if choice is false then return ""\n'
    "  return item 1 of choice\n"
    "end run"
)


class Asker(Protocol):
    """The user's voice: a notification, or a question with an optional answer."""

    async def notify(self, title: str, body: str, subtitle: str | None = None) -> None:
        """Show a one-way notification; never waits for the user."""
        ...

    async def choose(
        self, title: str, prompt: str, buttons: list[str], timeout_s: float
    ) -> str | None:
        """Return the button the user pressed, or ``None`` when it closed or timed out."""
        ...

    async def text(self, title: str, prompt: str, timeout_s: float) -> str | None:
        """Return the text the user typed, or ``None`` when it closed or timed out."""
        ...

    async def pick(
        self, title: str, prompt: str, options: list[str], timeout_s: float
    ) -> str | None:
        """Return the option the user picked, or ``None`` when it closed or timed out."""
        ...


class MacAsker:
    """The real dialogs, through ``/usr/bin/osascript`` (macOS only)."""

    async def _run(self, script: str, args: list[object], timeout_s: float) -> str | None:
        process = await asyncio.create_subprocess_exec(
            OSASCRIPT,
            "-e",
            script,
            *[str(arg) for arg in args],
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout_s)
        except TimeoutError:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            return None
        if process.returncode != 0:
            return None
        return stdout.decode("utf-8", "replace").strip() or None

    async def notify(self, title: str, body: str, subtitle: str | None = None) -> None:
        await self._run(_NOTIFY, [title, body, subtitle or ""], 5.0)

    async def choose(
        self, title: str, prompt: str, buttons: list[str], timeout_s: float
    ) -> str | None:
        seconds = max(1, int(timeout_s))
        answer = await self._run(_CHOOSE, [title, prompt, seconds, *buttons], seconds + 5.0)
        return answer if answer in buttons else None

    async def text(self, title: str, prompt: str, timeout_s: float) -> str | None:
        seconds = max(1, int(timeout_s))
        return await self._run(_TEXT, [title, prompt, seconds], seconds + 5.0)

    async def pick(
        self, title: str, prompt: str, options: list[str], timeout_s: float
    ) -> str | None:
        answer = await self._run(_PICK, [title, prompt, *options], timeout_s)
        return answer if answer in options else None


class NullAsker:
    """No dialogs: log notifications, answer every question with ``None``."""

    async def notify(self, title: str, body: str, subtitle: str | None = None) -> None:
        logger.info("Notification (%s): %s — %s", subtitle or "info", title, body)

    async def choose(
        self, title: str, prompt: str, buttons: list[str], timeout_s: float
    ) -> str | None:
        return None

    async def text(self, title: str, prompt: str, timeout_s: float) -> str | None:
        return None

    async def pick(
        self, title: str, prompt: str, options: list[str], timeout_s: float
    ) -> str | None:
        return None
