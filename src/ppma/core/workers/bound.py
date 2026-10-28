"""The exact work a dispatch serves, from its bound entries (ADR-0041 points 1 and 5 rule 1).

Deterministic and model-free: a model names the entries a dispatch is about, never its key.
One active ``commitment`` carrying an app's work URI (ADR-0039) gives that URI; else one bound
``goal`` or ``commitment`` entry gives ``entry:<id>``; anything else (none, or two candidate
works) gives no key, and the mission runs without a Worker.

A dispatch binds every entry that shaped it, so several commitments routinely come along with
the one the mission is about (#1862). When their URIs disagree, the goal text settles it: a URI
whose item number the goal names (``#7``, or the URI itself) is the work; two named URIs, or
none, still give no key.
"""

import re
from collections.abc import Iterable

from ppma.core.surface import Entries
from ppma.core.surface.identity import WORK_FIELD
from ppma.core.workers.keys import entry_key, work_key

GOAL = "goal"
COMMITMENT = "commitment"
WORK_CATEGORIES = frozenset({GOAL, COMMITMENT})


def _uri(data_value: object) -> str | None:
    if not isinstance(data_value, str):
        return None
    try:
        return work_key(data_value.strip())
    except ValueError:
        return None


_NUMBER = re.compile(r"/(?:issues|pulls)/(\d+)$")


def _named(uri: str, text: str) -> bool:
    """Whether ``text`` names the work ``uri``: by the whole URI or by ``#<number>``."""
    if not text:
        return False
    if uri in text:
        return True
    match = _NUMBER.search(uri)
    return match is not None and re.search(rf"#{match.group(1)}(?!\d)", text) is not None


def dispatch_work(entries: Entries, bound: Iterable[str], *, text: str = "") -> str | None:
    """The Worker key of a dispatch bound to ``bound`` entry ids, or ``None``.

    ``text`` is the mission's goal: it names the work when the bound commitments disagree.
    """
    works: list[str] = []
    for entry_id in dict.fromkeys(bound):
        entry = entries.get(entry_id)
        if entry is None or not entry.active or entry.category not in WORK_CATEGORIES:
            continue
        works.append(entry_id)
    uris = {
        uri
        for entry_id in works
        if entries[entry_id].category == COMMITMENT
        and (uri := _uri(entries[entry_id].claim.data.get(WORK_FIELD))) is not None
    }
    if len(uris) > 1:
        named = {uri for uri in uris if _named(uri, text)}
        return next(iter(named)) if len(named) == 1 else None
    if uris:
        return next(iter(uris))
    return entry_key(works[0]) if len(works) == 1 else None
