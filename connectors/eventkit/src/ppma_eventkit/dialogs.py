"""How the connector talks to the user: a notification and the confirmation dialogs.

The SDK shows a command below a tool's threshold as a *pending confirmation*; this connector asks
the user about it through an :class:`Asker`. On macOS that is a native dialog driven by
``osascript``; elsewhere (or with ``--no-dialogs``) :class:`NullAsker` records and declines.
Values are passed to the script as ``on run argv`` arguments, never interpolated into the script
text, so a title with quotes cannot break or inject anything.
"""

import asyncio
import logging
from typing import Protocol

logger = logging.getLogger(__name__)

OSASCRIPT = "/usr/bin/osascript"

NOTIFY = """on run argv
\tdisplay notification (item 1 of argv) with title (item 2 of argv) subtitle (item 3 of argv)
end run"""

CHOOSE = """on run argv
\tset buttonList to {}
\trepeat with i from 4 to (count of argv)
\t\tset end of buttonList to item i of argv
\tend repeat
\tdisplay dialog (item 1 of argv) with title (item 3 of argv) buttons buttonList ¬
\t\tdefault button (item 4 of argv) giving up after (item 2 of argv) as integer
\treturn button returned of result
end run"""

TEXT = """on run argv
\tdisplay dialog (item 1 of argv) with title (item 3 of argv) default answer "" ¬
\t\tgiving up after (item 2 of argv) as integer
\treturn text returned of result
end run"""

PICK = """on run argv
\tset optionList to {}
\trepeat with i from 4 to (count of argv)
\t\tset end of optionList to item i of argv
\tend repeat
\twith timeout of (item 3 of argv) as integer seconds
\t\tset chosen to choose from list optionList with title (item 2 of argv) ¬
\t\t\twith prompt (item 1 of argv)
\tend timeout
\tif chosen is false then return ""
\treturn item 1 of chosen
end run"""


class Asker(Protocol):
    """What the connector needs from the user's UI."""

    async def notify(self, title: str, body: str, subtitle: str | None = None) -> None:
        """Show a notification; never blocks on an answer."""
        ...

    async def choose(
        self, title: str, prompt: str, buttons: list[str], timeout_s: float
    ) -> str | None:
        """Ask the user to pick one button; ``None`` means closed or timed out."""
        ...

    async def text(self, title: str, prompt: str, timeout_s: float) -> str | None:
        """Ask the user for a line of text; ``None`` means closed or timed out."""
        ...

    async def pick(
        self, title: str, prompt: str, options: list[str], timeout_s: float
    ) -> str | None:
        """Ask the user to pick one option; ``None`` means closed or timed out."""
        ...


class NullAsker:
    """No native UI (non-macOS or ``--no-dialogs``): log notifications, decline every ask."""

    async def notify(self, title: str, body: str, subtitle: str | None = None) -> None:
        """Log the notification instead of showing it."""
        logger.info("Notify %r: %s (%s)", title, body, subtitle or "info")

    async def choose(
        self, title: str, prompt: str, buttons: list[str], timeout_s: float
    ) -> str | None:
        """Never answer: the command stays pending and the SDK expires it."""
        return None

    async def text(self, title: str, prompt: str, timeout_s: float) -> str | None:
        """Never answer."""
        return None

    async def pick(
        self, title: str, prompt: str, options: list[str], timeout_s: float
    ) -> str | None:
        """Never answer."""
        return None


class MacAsker:
    """Native dialogs through ``osascript``; values travel as argv, never as script text."""

    async def _run(self, script: str, args: list[str], timeout_s: float) -> str | None:
        """Run one AppleScript; return its trimmed output, or ``None`` on cancel/failure."""
        process = await asyncio.create_subprocess_exec(
            OSASCRIPT,
            "-e",
            script,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=max(timeout_s, 1.0))
        except TimeoutError:
            process.kill()
            await process.wait()
            return None
        if process.returncode != 0:
            return None
        return stdout.decode("utf-8").strip()

    async def notify(self, title: str, body: str, subtitle: str | None = None) -> None:
        """Show a notification (title, subtitle, body)."""
        await self._run(NOTIFY, [body, title, subtitle or ""], 10.0)

    async def choose(
        self, title: str, prompt: str, buttons: list[str], timeout_s: float
    ) -> str | None:
        """Show a dialog with ``buttons`` and return the one pressed, or ``None``."""
        answer = await self._run(
            CHOOSE,
            [prompt, str(int(timeout_s)), title, *(buttons or [""])],
            timeout_s + 5.0,
        )
        return answer or None

    async def text(self, title: str, prompt: str, timeout_s: float) -> str | None:
        """Show a text dialog and return what was typed, or ``None``."""
        return await self._run(TEXT, [prompt, str(int(timeout_s)), title], timeout_s + 5.0)

    async def pick(
        self, title: str, prompt: str, options: list[str], timeout_s: float
    ) -> str | None:
        """Show a list chooser and return the picked option, or ``None``."""
        return await self._run(
            PICK,
            [prompt, title, str(int(timeout_s)), *options],
            timeout_s + 5.0,
        )
