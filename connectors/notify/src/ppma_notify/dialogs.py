"""How the notify connector asks the person on this Mac (shared App SDK design, #548).

Every connector asks the user the same way: a small :class:`Asker` protocol with one notification
and three question shapes. :class:`MacAsker` runs ``/usr/bin/osascript`` with the AppleScript on
argv and every value passed as an ``on run argv`` argument, so no value is ever interpolated into
the script text (no quoting bugs, no injection). :class:`NullAsker` is used off macOS or with
``--no-dialogs``: notifications are logged and every question is left unanswered. A question
returns the answer, ``None`` when the person closed it, or raises :class:`NoAnswer` when it timed
out or could not be shown, so a caller never mistakes silence for a refusal. Tests use a
``FakeAsker``; none of this touches the network.
"""

from __future__ import annotations

import asyncio
import logging
import math
from contextlib import suppress
from typing import Protocol

LOG = logging.getLogger("ppma_notify.dialogs")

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


class NoAnswer(Exception):
    """The question timed out or could not be shown: nobody answered, nobody refused."""


class Asker(Protocol):
    """One notification and three question shapes.

    A question returns the answer, or ``None`` when the person closed it; it raises
    :class:`NoAnswer` when it timed out or cannot be shown here.
    """

    async def notify(self, title: str, body: str, subtitle: str | None = None) -> None: ...

    async def choose(
        self, title: str, prompt: str, buttons: list[str], timeout_s: float
    ) -> str | None: ...

    async def text(self, title: str, prompt: str, timeout_s: float) -> str | None: ...

    async def pick(
        self, title: str, prompt: str, options: list[str], timeout_s: float
    ) -> str | None: ...


class MacAsker:
    """Ask through macOS's own dialogs, driven by ``osascript`` with values as argv."""

    def notify_argv(self, title: str, body: str, subtitle: str | None = None) -> list[str]:
        """The argv for a notification, values passed as ``on run argv`` arguments."""
        if subtitle:
            return [OSASCRIPT, "-e", NOTIFY_SUBTITLE_SCRIPT, title, body, subtitle]
        return [OSASCRIPT, "-e", NOTIFY_SCRIPT, title, body]

    def choose_argv(
        self, title: str, prompt: str, buttons: list[str], timeout_s: float
    ) -> list[str]:
        """The argv for a buttons dialog; each button is a separate argument."""
        seconds = max(1, math.ceil(timeout_s))
        return [OSASCRIPT, "-e", CHOOSE_SCRIPT, title, prompt, str(seconds), *buttons]

    def text_argv(self, title: str, prompt: str, timeout_s: float) -> list[str]:
        """The argv for a free-text dialog (``default answer ""``)."""
        seconds = max(1, math.ceil(timeout_s))
        return [OSASCRIPT, "-e", TEXT_SCRIPT, title, prompt, str(seconds)]

    def pick_argv(self, title: str, prompt: str, options: list[str]) -> list[str]:
        """The argv for a ``choose from list`` dialog; each option is a separate argument."""
        return [OSASCRIPT, "-e", PICK_SCRIPT, title, prompt, *options]

    async def notify(self, title: str, body: str, subtitle: str | None = None) -> None:
        """Show a notification; never blocks the connector on it."""
        await self._spawn(self.notify_argv(title, body, subtitle), timeout_s=NOTIFY_TIMEOUT)

    async def choose(
        self, title: str, prompt: str, buttons: list[str], timeout_s: float
    ) -> str | None:
        """Show a buttons dialog; ``None`` when closed before choosing."""
        return await self._run(self.choose_argv(title, prompt, buttons, timeout_s), timeout_s)

    async def text(self, title: str, prompt: str, timeout_s: float) -> str | None:
        """Show a free-text dialog; ``None`` when closed before answering."""
        return await self._run(self.text_argv(title, prompt, timeout_s), timeout_s)

    async def pick(
        self, title: str, prompt: str, options: list[str], timeout_s: float
    ) -> str | None:
        """Show a ``choose from list`` dialog; ``None`` when closed before choosing."""
        return await self._run(self.pick_argv(title, prompt, options), timeout_s)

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
            if f"({USER_CANCELED})".encode() in err:
                return None
            if f"({GAVE_UP})".encode() in err:
                raise NoAnswer("the dialog timed out")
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

    async def notify(self, title: str, body: str, subtitle: str | None = None) -> None:
        """Log a notification that would have been shown."""
        LOG.info("Notification (%s): %s — %s", subtitle or "info", title, body)

    async def choose(
        self, title: str, prompt: str, buttons: list[str], timeout_s: float
    ) -> str | None:
        """Show no buttons dialog: nobody can answer here."""
        raise NoAnswer("no dialogs here")

    async def text(self, title: str, prompt: str, timeout_s: float) -> str | None:
        """Show no free-text dialog: nobody can answer here."""
        raise NoAnswer("no dialogs here")

    async def pick(
        self, title: str, prompt: str, options: list[str], timeout_s: float
    ) -> str | None:
        """Show no list dialog: nobody can answer here."""
        raise NoAnswer("no dialogs here")


def _kill(process: asyncio.subprocess.Process) -> None:
    """Kill a dialog process, tolerating one that already exited."""
    with suppress(ProcessLookupError):
        process.kill()
