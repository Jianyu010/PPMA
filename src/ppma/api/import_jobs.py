"""How the PPMA app lists an import: one ``ImportJob`` per session, in plain words (#530, #611).

``job`` turns an import session record into the job the GUI shows (docs/specs/ppma-app.md §3.4).
Its ``detail`` is written for the owner: how much PPMA learned from the files, and, for the parts
its agent did not read, why in plain words (an engine refusal names the kinds of details the agent
may not see). The Core's own failure text is kept in ``reasons``.

Reading again posts a new session for the
same kept files, so only the newest import of those files may offer to read them again (#611);
``offers`` says which ones may.
"""

import re
from collections.abc import Mapping, Sequence
from typing import Any

from ppma_contracts.envelope import ResourceRef

SOURCE_PREFIX = "the PPMA app: "

_CHUNK = re.compile(r"^chunk (\d+): ")
_REFUSED = re.compile(r"(\S+) \(([\w-]+)\) is not cleared for ([a-z_, ]+); nothing was sent")


def _things(count: int) -> str:
    if count == 0:
        return "PPMA learned nothing from these files yet."
    return f"PPMA learned {count} {'thing' if count == 1 else 'things'} from these files."


def _words(items: Sequence[str], word: str = "and") -> str:
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} {word} {items[-1]}"


def _parts(numbers: Sequence[int], total: int) -> str:
    shown = sorted(set(numbers))
    noun = "part" if len(shown) == 1 else "parts"
    if not shown:
        return "some parts"
    return f"{noun} {_words([str(n) for n in shown])}" + (f" of {total}" if total else "")


def _why(failures: Sequence[str], total: int) -> str:
    """The plain-language reason for the parts PPMA's agent did not read."""
    refused: dict[tuple[str, tuple[str, ...]], list[int]] = {}
    other: list[int] = []
    loose = 0
    for failure in failures:
        chunk = _CHUNK.match(failure)
        number = int(chunk.group(1)) if chunk else 0
        found = _REFUSED.search(failure)
        if found is not None:
            labels = tuple(sorted(label.strip() for label in found.group(3).split(",")))
            refused.setdefault((found.group(1), labels), []).append(number)
        elif number:
            other.append(number)
        else:
            loose += 1
    sentences = []
    for (engine, labels), numbers in refused.items():
        skipped = _parts([n for n in numbers if n], total)
        sentences.append(
            f"PPMA's agent ({engine}) may not see {_words(labels, 'or')} details, so PPMA "
            f"skipped {skipped} of these files. Nothing was sent."
        )
    if other:
        skipped = _parts(other, total)
        sentences.append(f"PPMA's agent could not read {skipped}: it ran into an error.")
    if loose:
        sentences.append(
            "Then the import stopped on an error."
            if sentences
            else "PPMA's agent could not read these files: it ran into an error."
        )
    return " ".join(sentences)


def job(import_id: str, record: dict[str, Any]) -> dict[str, Any]:
    """One ``ImportJob`` (docs/specs/ppma-app.md §3.4) from an import session record."""
    status = record.get("status")
    chunks = record.get("chunks") or []
    failures = [str(f) for f in record.get("failures") or []]
    if status == "closed":
        state, events = "done", record.get("events")
        detail = _things(int(record.get("entries_created") or 0))
        if failures:
            detail = f"{detail} {_why(failures, len(chunks))}"
    elif status == "failed":
        state, events = "failed", record.get("events")
        detail = _why(failures, len(chunks)) if failures else "The import failed."
    elif chunks:
        state, events = "importing", record.get("events")
        part = min(int(record.get("chunks_done") or 0) + 1, len(chunks))
        detail = f"Reading part {part} of {len(chunks)}."
    else:
        state, events, detail = "queued", None, "Waiting to be read."
    source = str(record.get("source") or "")
    return {
        "import_id": import_id,
        "file_name": source.removeprefix(SOURCE_PREFIX),
        "format_id": None,
        "sensitivity": record.get("sensitivity"),
        "status": state,
        "detail": detail,
        "reasons": failures,
        "events": events,
        "created_at": record.get("started_at"),
        "finished_at": record.get("closed_at"),
        # #530: parts that could not be read (an engine refused them, say) can be read again;
        # #611: unless the same files were read again since (see ``offers``).
        "can_read_again": state in ("done", "failed") and bool(failures),
    }


def offers(
    jobs: Sequence[dict[str, Any]],
    files: Mapping[str, Sequence[ResourceRef] | None],
    again_of: Mapping[str, str],
) -> set[str]:
    """The ids of the imports that may offer to read their files again (#530, #611).

    An import with parts that could not be read offers it while it has kept files (``files``:
    its ``import.item`` resources) and no later import holds the same files: the same set of
    ``files://`` URIs, or a read-again of it (``again_of``: new import id → the import read again)
    that is still on its way or has files of its own. So reading again moves the offer to the new
    import at once, and the offer comes back only if that read fails too. A read-again that ended
    before it was split into parts has no files to read again, so the import it read stays the one
    that offers.
    """
    by_id = {str(item["import_id"]): item for item in jobs}

    def key(import_id: str) -> tuple[str, ...] | None:
        refs = files.get(import_id)
        return tuple(sorted(ref.uri for ref in refs)) if refs else None

    def replaces(newer: str, older: str) -> bool:
        if again_of.get(newer) == older:
            item = by_id.get(newer)
            ended = item is not None and item["status"] in ("done", "failed")
            return not ended or key(newer) is not None
        mine, theirs = key(older), key(newer)
        later = str(by_id[newer].get("created_at") or "") > str(
            by_id[older].get("created_at") or ""
        )
        return later and mine is not None and mine == theirs

    found: set[str] = set()
    for import_id, item in by_id.items():
        if not item["can_read_again"] or key(import_id) is None:
            continue
        newer = {*by_id, *(new for new, old in again_of.items() if old == import_id)}
        if not any(replaces(other, import_id) for other in newer - {import_id}):
            found.add(import_id)
    return found
