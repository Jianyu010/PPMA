"""Keep AGENTS.md §2 (Status) short: one summary entry per night (#731).

Agents add a Status entry with every change as its own file, ``docs/status/YYYY-MM-DD-<slug>.md``
holding one bullet, so parallel PRs never edit the same lines (#809); nobody edits §2 by hand.
Each night this folds every entry file, and any dated entry still in §2 that no summary holds
(entries written there before #809), into one summary entry, placed above the older summaries in §2:

    - 2026-10-19 — **Since the last nightly** (3 changes, in `docs/status-log.md`): <summary>

The folded entries move verbatim into ``docs/status-log.md`` (oldest first) and their files are
deleted, so nothing is lost. An entry file whose text does not start with its dated bullet gets
the date of its file name.
§2 keeps the ``KEEP`` newest summaries; older summaries are dropped (their entries are in the
log). Undated bullets stay where they are. The summary text comes from a model behind an
OpenAI-compatible gateway (the soak's; ``--base-url``, ``--model``, ``PPMA_LLM_API_KEY``); when
that fails, the summary lists the folded entries' bold titles instead, so the night still folds.

- ``python3 -m scripts.ci_status_summary local [--day D] [--text T]`` folds the working tree.
- ``python3 -m scripts.ci_status_summary pr [--dry-run]`` (the nightly's ``status-summary`` job,
  main's code on a ``ppma-gate`` runner, REST API only) folds ``main``'s head and opens or updates
  one PR from ``status-summary/nightly`` with ``PPMA_MERGE_TOKEN`` (a PR opened with the
  workflow's token starts no workflows). It takes the automatic route to ``merge-gate`` like any
  PR; if it has not merged by the next night, that night remakes it from the newer head.

Standard library only. The fold is a pure function, tested without GitHub or a model.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from scripts.ci_gate import GitHub

KEEP = 10
AGENTS = "AGENTS.md"
LOG = "docs/status-log.md"
ENTRIES = "docs/status"
BASE = "main"
BRANCH = "status-summary/nightly"
ISSUE = "#731"
TITLE = "docs: fold the day's AGENTS.md status entries into one summary"
SUMMARY_LABEL = "Since the last nightly"
MODEL = "DeepSeek-V4.1-Flash-1017"
BASE_URL = "http://127.0.0.1:18081/v1"
WIDTH = 100

STATUS_HEADING = re.compile(r"^## 2\. ")
NEXT_HEADING = re.compile(r"^## ")
BULLET = re.compile(r"^- ")
DATED = re.compile(r"^- (\d{4}-\d{2}-\d{2})\b")
SUMMARY = re.compile(r"^- \d{4}-\d{2}-\d{2} — \*\*" + re.escape(SUMMARY_LABEL) + r"\*\*")
TITLE_TEXT = re.compile(r"\*\*((?:(?!\n\s*\n).)+?)\*\*", re.S)
HEADING = re.compile(r"^#+\s*(?:\d{4}-\d{2}-\d{2}\s*[—\u2013:-]\s*)?")
ENTRY_FILE = re.compile(r"^(\d{4}-\d{2}-\d{2})-[^/]+\.md$")

LOG_HEADER = """# Status log

Status entries (`docs/status/`, AGENTS.md §2) as their authors wrote them, oldest first. Each
night they are folded into one summary in AGENTS.md §2 and moved here
(`scripts/ci_status_summary.py`, #731, #809). Each entry describes what was true on its date;
`ARCHITECTURE.md`, the ADRs and the specs say what is true now.
"""

PROMPT = """You maintain the Status section of AGENTS.md, the guide every coding agent reads first
in the PPMA repository. Below are the Status entries added since the last nightly summary. Write
ONE summary of them for that section: plain English, at most 120 words, the changes that matter
to someone working in the repository next (what now exists or behaves differently, and where),
in the entries' own terms. Keep names of commands, flags, files and routes exact. Name the
issue numbers (#n) of the most important changes. No preamble, no list, no markdown headings:
just the sentences.

Entries:

{entries}
"""


def _items(lines: list[str]) -> tuple[list[str], list[list[str]]]:
    """The lines before the first bullet, and each bullet with the lines that follow it."""
    head: list[str] = []
    items: list[list[str]] = []
    for line in lines:
        if BULLET.match(line):
            items.append([line])
        elif items:
            items[-1].append(line)
        else:
            head.append(line)
    return head, items


def _blocks(lines: list[str]) -> list[list[str]]:
    """§2's lines as blocks: a bullet with its indented lines, or one line of anything else.

    Text that is not indented under a bullet (the section's intro, a note) is its own block, so
    it stays in §2 wherever it sits, also below an entry someone placed above it. A blank line
    belongs to the bullet when indented text follows it (a bullet's second paragraph).
    """

    def indented(line: str) -> bool:
        return line[:1].isspace() and bool(line.strip())

    blocks: list[list[str]] = []
    for i, line in enumerate(lines):
        in_bullet = bool(blocks) and _is_bullet(blocks[-1])
        if BULLET.match(line) or not in_bullet:
            blocks.append([line])
        elif indented(line):
            blocks[-1].append(line)
        elif not line.strip():
            following = next((n for n in lines[i + 1 :] if n.strip()), "")
            if indented(following):
                blocks[-1].append(line)
            else:
                blocks.append([line])
        else:
            blocks.append([line])
    return blocks


def _is_bullet(block: list[str]) -> bool:
    return bool(BULLET.match(block[0]))


def _join(blocks: list[list[str]]) -> list[str]:
    """The blocks as lines: one blank line between paragraphs, none at either end."""
    out: list[str] = []
    for block in blocks:
        if _is_bullet(block) and out and out[-1].strip():
            out.append("")  # a bullet after text
        for line in block:
            if not line.strip() and (not out or not out[-1].strip()):
                continue
            out.append(line)
        if _is_bullet(block) and out and out[-1].strip():
            out.append("")
    while out and not out[-1].strip():
        out.pop()
    return out


def _date(item: list[str]) -> str | None:
    found = DATED.match(item[0])
    return found.group(1) if found else None


def _strip(item: list[str]) -> list[str]:
    end = len(item)
    while end > 1 and not item[end - 1].strip():
        end -= 1
    return item[:end]


def _section(agents: str) -> tuple[list[str], int, int]:
    lines = agents.split("\n")
    start = next((i for i, line in enumerate(lines) if STATUS_HEADING.match(line)), None)
    if start is None:
        raise ValueError(f"{AGENTS} has no '## 2. ' heading")
    end = next(
        (i for i in range(start + 1, len(lines)) if NEXT_HEADING.match(lines[i])), len(lines)
    )
    return lines, start, end


def _real_date(text: str | None) -> bool:
    try:
        date.fromisoformat(str(text))
    except ValueError:
        return False
    return True


def _due(item: list[str], on: str | None) -> bool:
    """A dated §2 entry no summary holds; one with no real date stays where it is."""
    found = _date(item)
    return (
        found is not None
        and _real_date(found)
        and not SUMMARY.match(item[0])
        and on in (None, found)
    )


Files = dict[str, str]
"""Entry files: name in ``docs/status/`` → text."""


def entry_files(names: list[str]) -> list[str]:
    """The names that are entry files (``YYYY-MM-DD-<slug>.md``), in date order."""
    return sorted(name for name in names if ENTRY_FILE.match(name))


def file_entry(name: str, text: str) -> list[str]:
    """One entry file as a §2 bullet's lines: its text, dated by its name when it is not.

    A blank file is no entry (``[]``): it is neither folded nor deleted. Continuation lines keep
    their own indentation under the bullet.
    """
    if not text.strip():
        return []
    lines = _strip(text.strip("\n").split("\n"))
    if DATED.match(lines[0]):
        return lines
    first = HEADING.sub("", lines[0].removeprefix("- ").strip())
    rest = [f"  {line}" if line.strip() else "" for line in lines[1:]]
    return [f"- {name[:10]} — {first}", *rest]


def _file_items(files: Files | None, on: str | None) -> list[tuple[str, list[str]]]:
    """The entry files to fold. A blank one, or one dated with no real date, is left in place."""
    files = files or {}
    items = [(name, file_entry(name, files[name])) for name in entry_files(list(files))]
    for name, item in items:
        if item and not _real_date(_date(item)):
            print(f"::warning::{ENTRIES}/{name}: {_date(item)} is not a date; not folded")
    return [
        (name, item)
        for name, item in items
        if item and _real_date(_date(item)) and on in (None, _date(item))
    ]


def pending(agents: str, on: str | None = None, files: Files | None = None) -> list[str]:
    """The entries no summary holds yet (only those dated ``on``, if given).

    The dated entries still in §2 come first, then the entry files in date order.
    """
    lines, start, end = _section(agents)
    blocks = _blocks(lines[start + 1 : end])
    listed = ["\n".join(b) for b in blocks if _is_bullet(b) and _due(b, on)]
    return listed + ["\n".join(item) for _, item in _file_items(files, on)]


def titles(entries: list[str]) -> str:
    """The fallback summary: each folded entry's bold title."""
    found = (TITLE_TEXT.search(e) for e in entries)
    names = [" ".join(m.group(1).split()).rstrip(":").strip() for m in found if m]
    return "; ".join(names) + "." if names else f"{len(entries)} changes."


def summary_entry(day: date, text: str, entries: list[str]) -> list[str]:
    """The summary bullet, wrapped like the rest of AGENTS.md."""
    count = f"{len(entries)} change{'s' if len(entries) != 1 else ''}"
    lead = f"- {day.isoformat()} — **{SUMMARY_LABEL}** ({count}, in `{LOG}`):"
    words = [*lead.split(" "), *" ".join(text.split()).split(" ")]
    lines: list[str] = []
    line = ""
    for word in words:
        candidate = f"{line} {word}" if line else word
        if line and len(candidate) > WIDTH:
            lines.append(line)
            line = "  " + word
        else:
            line = candidate
    lines.append(line)
    return lines


@dataclass(frozen=True)
class Folded:
    """The fold's result: both files' new text, how many entries it folded, the files it used."""

    agents: str
    log: str
    folded: int
    removed: tuple[str, ...] = ()


def fold(
    agents: str,
    log: str | None,
    day: date | None,
    text: str,
    keep: int = KEEP,
    on: str | None = None,
    files: Files | None = None,
) -> Folded:
    """Fold the pending entries (dated ``on``, if given) into one summary for ``day``.

    With no ``day`` the summary takes the newest folded entry's date (the nightly runs after
    midnight, so its own date would be the next day's), never older than the newest summary.
    The summary goes above the others; text that is no entry stays where it is. §2 then holds
    at most ``keep`` summaries: the lowest in the list beyond that are dropped. ``removed`` names
    the entry files folded, to delete.
    """
    lines, start, end = _section(agents)
    blocks = _blocks(lines[start + 1 : end])
    moving = [i for i, b in enumerate(blocks) if _is_bullet(b) and _due(b, on)]
    from_files = _file_items(files, on)
    if not moving and not from_files:
        return Folded(agents, log if log is not None else LOG_HEADER, 0)
    moved = [blocks[i] for i in moving] + [item for _, item in from_files]
    # A summary goes above the others, so their order in the list is their age: the lowest go
    # first, and a back-dated entry never dates the new one below the newest held.
    summaries = [i for i, b in enumerate(blocks) if _is_bullet(b) and SUMMARY.match(b[0])]
    if day is None:
        dates = [str(_date(item)) for item in moved] + [str(_date(blocks[i])) for i in summaries]
        day = date.fromisoformat(max(d for d in dates if _real_date(d)))
    summary = summary_entry(day, text, ["\n".join(item) for item in moved])
    # §2 keeps the newest summaries; the ones it drops move into the log verbatim, so the
    # oldest night's record is not lost (the trim is a move, never a delete).
    dropped = summaries[max(keep - 1, 0) :]
    gone = set(moving) | set(dropped)
    # Above the newest summary; with none yet, where the first entry was.
    bullets = [i for i, b in enumerate(blocks) if _is_bullet(b)]
    at = summaries[0] if summaries else (bullets[0] if bullets else len(blocks))
    # A removed bullet leaves a blank line, so the text around it stays two paragraphs.
    left = [[""] if i in gone else b for i, b in enumerate(blocks)]
    kept = [*left[:at], summary, *left[at:]]
    body = _join(kept)
    new_agents = "\n".join([*lines[: start + 1], "", *body, "", *lines[end:]])

    log_head, log_items = _items((log if log is not None else LOG_HEADER).split("\n"))
    while log_head and not log_head[-1].strip():
        log_head.pop()
    entries = (
        [_strip(item) for item in log_items]
        + moved
        + [_strip(blocks[i]) for i in dropped if i not in set(moving)]
    )
    entries.sort(key=lambda item: _date(item) or "")  # stable: one date keeps its order
    new_log = "\n".join([*log_head, "", *(line for item in entries for line in item), ""])
    removed = tuple(name for name, _ in from_files)
    return Folded(new_agents, new_log, len(moved), removed)


Summarize = Callable[[list[str]], str]
"""The pending entries → the summary text."""


def model_summary(base_url: str, model: str, api_key: str | None) -> Summarize:
    """A summary from an OpenAI-compatible ``/chat/completions`` (titles when it fails)."""

    def summarize(entries: list[str]) -> str:
        body = {
            "model": model,
            "messages": [{"role": "user", "content": PROMPT.format(entries="\n\n".join(entries))}],
            "temperature": 0,
        }
        request = urllib.request.Request(
            f"{base_url.rstrip('/')}/chat/completions",
            data=json.dumps(body).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        if api_key:
            request.add_header("Authorization", f"Bearer {api_key}")
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                answer = json.loads(response.read())
            text = str(answer["choices"][0]["message"]["content"] or "").strip()
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            print(f"::warning::summary model failed ({exc}); listing titles instead")
            return titles(entries)
        if not text or "\n#" in text or len(text.split()) > 200:
            print("::warning::summary model gave no usable summary; listing titles instead")
            return titles(entries)
        return text

    return summarize


class Repo:
    """The REST calls of ``pr``, on one repository."""

    def __init__(self, gh: GitHub) -> None:
        self.gh = gh

    def head(self) -> str:
        return str(self.gh.call("GET", f"/git/ref/heads/{BASE}")["object"]["sha"])

    def file(self, path: str, ref: str) -> str | None:
        try:
            data = self.gh.call("GET", f"/contents/{path}?ref={ref}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        if data.get("encoding") != "base64":
            # Past 1 MiB the contents API sends no content ("encoding": "none"); the blob has it.
            data = self.gh.call("GET", f"/git/blobs/{data['sha']}")
        if data.get("encoding") != "base64":
            raise ValueError(f"{path} at {ref}: no base64 content ({data.get('encoding')!r})")
        return base64.b64decode(data["content"]).decode("utf-8")

    def entries(self, ref: str) -> Files:
        """The entry files in ``docs/status/`` at ``ref`` (none if the directory is missing)."""
        try:
            listing = self.gh.call("GET", f"/contents/{ENTRIES}?ref={ref}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {}
            raise
        names = [str(item["name"]) for item in listing or [] if item.get("type") == "file"]
        found: Files = {}
        for name in entry_files(names):
            text = self.file(f"{ENTRIES}/{name}", ref)
            if text is not None:
                found[name] = text
        return found

    def commit(self, parent: str, files: dict[str, str | None], message: str) -> str:
        """One commit on ``parent`` that writes each file, or deletes it when its text is None."""
        tree = self.gh.call("GET", f"/git/commits/{parent}")["tree"]["sha"]
        entries: list[dict[str, Any]] = []
        for path, content in files.items():
            if content is None:
                entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
                continue
            blob = self.gh.call("POST", "/git/blobs", {"content": content, "encoding": "utf-8"})
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        new_tree = self.gh.call("POST", "/git/trees", {"base_tree": tree, "tree": entries})
        made = self.gh.call(
            "POST",
            "/git/commits",
            {"message": message, "tree": new_tree["sha"], "parents": [parent]},
        )
        return str(made["sha"])

    def point(self, sha: str) -> None:
        try:
            self.gh.call("PATCH", f"/git/refs/heads/{BRANCH}", {"sha": sha, "force": True})
        except urllib.error.HTTPError as exc:
            if exc.code not in (404, 422):
                raise
            self.gh.call("POST", "/git/refs", {"ref": f"refs/heads/{BRANCH}", "sha": sha})

    def open_pull(self) -> dict[str, Any] | None:
        for pull in self.gh.pages(f"/pulls?state=open&base={BASE}"):
            repo = str(((pull["head"].get("repo") or {}).get("full_name")) or "")
            if pull["head"]["ref"] == BRANCH and repo == self.gh.repo:
                return pull
        return None


def pr_body(folded: int, keep: int) -> str:
    return (
        f"The nightly's status summary: the {folded} status entries added since the last summary "
        f"(`{ENTRIES}/` files and any dated AGENTS.md §2 entries) become one summary entry in §2, "
        f"move verbatim to `{LOG}`, and their files are deleted. §2 keeps the {keep} "
        "newest summaries (`scripts/ci_status_summary.py`). Made from `main`'s head; if it has not "
        "merged by the next night, that night remakes it from the newer head.\n\n"
        f"Part of {ISSUE}.\n"
    )


def open_pr(
    repo: Repo, day: date | None, summarize: Summarize, keep: int = KEEP, *, dry_run: bool = False
) -> str:
    """Fold ``main``'s head into the summary PR, or close a stale one."""
    head = repo.head()
    agents = repo.file(AGENTS, head)
    if agents is None:
        raise ValueError(f"{AGENTS} is missing on {BASE}")
    files = repo.entries(head)
    entries = pending(agents, files=files)
    pull = repo.open_pull()
    if not entries:
        if pull is not None and not dry_run:
            repo.gh.call("PATCH", f"/pulls/{pull['number']}", {"state": "closed"})
            return f"pr: nothing to fold; closed #{pull['number']}"
        return "pr: nothing to fold"
    if dry_run:
        return f"pr: would fold {len(entries)} entries on {head[:7]}"
    result = fold(agents, repo.file(LOG, head), day, summarize(entries), keep, files=files)
    writes: dict[str, str | None] = {AGENTS: result.agents, LOG: result.log}
    writes |= {f"{ENTRIES}/{name}": None for name in result.removed}
    sha = repo.commit(head, writes, TITLE)
    repo.point(sha)
    body = pr_body(result.folded, keep)
    if pull is None:
        made = repo.gh.call(
            "POST", "/pulls", {"title": TITLE, "head": BRANCH, "base": BASE, "body": body}
        )
        return f"pr: #{made['number']} folds {result.folded} entries"
    repo.gh.call("PATCH", f"/pulls/{pull['number']}", {"title": TITLE, "body": body})
    return f"pr: #{pull['number']} folds {result.folded} entries (updated)"


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``nightly.yml`` and for a local run."""
    parser = argparse.ArgumentParser(prog="ci_status_summary", description="AGENTS.md §2 summary")
    parser.add_argument("command", choices=("local", "pr"))
    parser.add_argument("--keep", type=int, default=KEEP)
    parser.add_argument(
        "--day", type=date.fromisoformat, help="the summary's date [the newest folded entry's]"
    )
    parser.add_argument("--text", help="local: the summary text (else the model's)")
    parser.add_argument("--on", help="local: fold only the entries of this date (YYYY-MM-DD)")
    parser.add_argument("--base-url", default=os.environ.get("PPMA_LLM_BASE_URL") or BASE_URL)
    parser.add_argument("--model", default=os.environ.get("PPMA_LLM_MODEL") or MODEL)
    parser.add_argument("--dry-run", action="store_true", help="pr: read only, write nothing")
    args = parser.parse_args(argv)
    day: date | None = args.day
    summarize = model_summary(args.base_url, args.model, os.environ.get("PPMA_LLM_API_KEY"))
    try:
        if args.command == "local":
            log = Path(LOG)
            agents = Path(AGENTS).read_text(encoding="utf-8")
            folder = Path(ENTRIES)
            names = entry_files([p.name for p in folder.iterdir()]) if folder.is_dir() else []
            files = {name: (folder / name).read_text(encoding="utf-8") for name in names}
            entries = pending(agents, args.on, files)
            if not entries:
                print("local: nothing to fold")
                return 0
            text = args.text or summarize(entries)
            old = log.read_text(encoding="utf-8") if log.exists() else None
            result = fold(agents, old, day, text, args.keep, args.on, files)
            Path(AGENTS).write_text(result.agents, encoding="utf-8")
            log.write_text(result.log, encoding="utf-8")
            for name in result.removed:
                (folder / name).unlink()
            print(f"local: folded {result.folded} entries")
        else:
            gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
            print(open_pr(Repo(gh), day, summarize, args.keep, dry_run=args.dry_run))
    except (ValueError, KeyError, OSError) as exc:  # OSError: HTTPError, URLError, timeouts
        print(f"::error::{args.command}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
