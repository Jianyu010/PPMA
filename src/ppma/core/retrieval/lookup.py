"""Lookup: read exactly the entries named, and nothing else (#1767 §5.2, from #1403 §4).

:func:`~ppma.core.retrieval.search.search_entries` answers "which entries might matter" with IDs;
this answers "give me those entries" with their full renderable content. It is a whitelist read:
the only thing it can do with an unknown ID is say so. It never searches again for something
similar, never takes a state key, file path or query fragment, and never widens the caller's view —
the view is the authority it was given, and every entry comes out of it or not at all.

The three ways an ID can fail are kept apart (:class:`~ppma.core.retrieval.types.DetailsBundle`)
because they mean different things to the model: *missing* is "this view holds no such entry",
*not allowed* is "it exists and you may not read it", and *stale* is "you named a version that has
since changed" — the entry still comes back, at its current version, because current text is what a
decision can safely rest on.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence

from ppma.core.retrieval.types import DetailsBundle, EntryView, entry_version
from ppma.core.surface.challenges import Challenge, challenges
from ppma.core.surface.entry import Entry
from ppma.core.surface.render import render_entry


def lookup_entries(
    entry_ids: Sequence[str],
    view: EntryView,
    *,
    expected_versions: Mapping[str, int] | None = None,
    work_answers: bool = True,
) -> DetailsBundle:
    """The entries ``entry_ids`` name, in that order, deduplicated, with what became of the rest.

    ``expected_versions`` is what a search returned, when the caller wants to know that the entry
    moved between the two steps: an entry whose version differs is reported in ``stale`` and is
    still returned at its current version. Omitting it reads whatever is current without judging.

    Each returned entry carries a digest of exactly the text it would render as
    (``DetailsBundle.render_digests``), so a read set can say what it read rather than only which
    ID it read, and a later render can be compared to it (#1767 §6.1). ``work_answers=False``
    digests the pointer rendering, for an ask that carries each open record's answer once in its
    own block and whose details block is rendered the same way (#2296).
    """
    wanted = tuple(dict.fromkeys(entry_ids))
    entries: list[Entry] = []
    missing: list[str] = []
    not_allowed: list[str] = []
    stale: list[str] = []
    for entry_id in wanted:
        entry = view.find(entry_id)
        if entry is None:
            if entry_id in view.unreadable:
                not_allowed.append(entry_id)
            else:
                missing.append(entry_id)
            continue
        version = entry_version(entry)
        expected = None if expected_versions is None else expected_versions.get(entry_id)
        if expected is not None and expected != version:
            stale.append(entry_id)
        entries.append(entry)
    return DetailsBundle(
        entries=tuple(entries),
        missing=tuple(missing),
        not_allowed=tuple(not_allowed),
        stale=tuple(stale),
        render_digests=render_digests(entries, view, work_answers=work_answers),
    )


def render_digests(
    entries: Sequence[Entry], view: EntryView, *, work_answers: bool = True
) -> dict[str, str]:
    """The digests of one set of entries exactly as a surface renders them together."""
    ordered = sorted(entries, key=lambda entry: (entry.times.first_seen, entry.entry_id))
    marks = challenges(ordered)
    return {
        entry.entry_id: render_digest(
            entry, view, challenge=marks.get(entry.entry_id), work_answers=work_answers
        )
        for entry in entries
    }


def render_digest(
    entry: Entry,
    view: EntryView,
    *,
    challenge: Challenge | None = None,
    work_answers: bool = True,
) -> str:
    """A digest of exactly the text this entry renders as in this view (#1767 §6.1).

    The same canonical form the rest of the Core digests values with (``sort_keys``, no spaces,
    UTF-8), so the digest is the text and not the object: a read set that records it can compare a
    later render against it without storing the text twice. ``work_answers`` is the rendering the
    caller's block uses: a details block leaves the answers to ``OPEN_WORK`` and digests the
    pointer lines it carries (#2296).
    """
    rendered = render_entry(
        entry, view.open_work_of(entry.entry_id), challenge, work_answers=work_answers
    )
    canonical = json.dumps(rendered, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
