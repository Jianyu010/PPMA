"""The exact work a dispatch serves, from its bound entries (ADR-0041 points 1 and 5 rule 1).

Deterministic and model-free: a model names the entries a dispatch is about, never its key.
One active ``commitment`` carrying an app's work URI (ADR-0039) gives that URI; else one bound
``goal`` or ``commitment`` entry gives ``entry:<id>``; anything else (none, or two candidate
works) gives no key, and the mission runs without a Worker.

A dispatch binds every entry that shaped it, so several commitments routinely come along with
the one the mission is about (#1862). When their URIs disagree, the goal text settles it: a
bound URI the goal carries whole, ending where the URI ends, is the work; else a ``#<item
number>`` that only one bound work carries. Two named works, or none, still give no key. A bare
number the goal spends on prose ("priority #1") rather than on the work is the one case this
cannot tell apart.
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


def _names_uri(uri: str, text: str) -> bool:
    """Whether ``text`` carries ``uri`` whole, ending where the URI ends (#1883 review F1).

    A plain substring test reads the work ``.../issues/18`` out of a goal that carries
    ``.../issues/1862``, and then two works answer at once.
    """
    return bool(text) and re.search(rf"{re.escape(uri)}(?![\w/-])", text) is not None


def _names_number(uri: str, text: str) -> bool:
    """Whether ``text`` carries ``#<item number>`` for ``uri``."""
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
        # A whole URI settles it first, so a goal that carries one is never left ambiguous by a
        # number it also mentions. A bare number is weaker: two bound works may share it (#7 in
        # two repositories), and then it names neither.
        named = {uri for uri in uris if _names_uri(uri, text)}
        if named:
            return next(iter(named)) if len(named) == 1 else None
        numbered = {uri for uri in uris if _names_number(uri, text)}
        return next(iter(numbered)) if len(numbered) == 1 else None
    if uris:
        return next(iter(uris))
    return entry_key(works[0]) if len(works) == 1 else None
