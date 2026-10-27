"""Sensitivity labels from provenance (ADR-0033 decisions 1-3).

An event's labels come from the owner's setting for its type in the space, else from its app's
manifest, else it is unlabelled, which counts as every sensitive label. An entry's sources are
the events that shaped it (``Entry.shaped_by``) plus those of every entry it links to,
transitively; an entry stored before ``shaped_by`` existed is an unknown source. Pure: the
caller hands in the manifests and the owner's labels.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from ppma.core.asking import Withheld
from ppma.core.surface.entry import UNKNOWN_SOURCE, Entry, EventSource
from ppma_contracts.manifest import AppManifest

GENERAL = "general"
"""The label that needs no clearance."""

HEALTH = "health"
"""The label the health-copy check reads (rule 21)."""

SENSITIVE = frozenset({HEALTH, "financial", "personal"})

ANY_TYPE = "*"
"""The type of a source or filter pattern that stands for every type of its app (``code:*``):
user filters only (``core.filters``)."""
"""What an unlabelled source counts as: every label that does need a clearance."""

Pair = tuple[str | None, str]
"""``(source app, label)``: one piece of a flow. The app is ``None`` when PPMA does not know it."""


@dataclass(frozen=True, slots=True)
class Labeller:
    """Resolves event sources to labels from the manifests and the owner's labels."""

    manifests: Mapping[str, AppManifest]
    owner_labels: Mapping[str, str]

    def labels(self, source: EventSource) -> frozenset[str]:
        """The labels one source carries; unlabelled or unknown counts as ``SENSITIVE``."""
        if source.owner_label is not None:
            return frozenset({source.owner_label})
        if source.type == ANY_TYPE and source.app is not None:
            # A user's filter on every type of an app (``code:*``, #1116): what the app declares.
            manifest = self.manifests.get(source.app)
            emits = manifest.emits if manifest is not None else ()
            if not emits:
                return SENSITIVE
            found: set[str] = set()
            for item in emits:
                found |= self.labels(EventSource(app=source.app, type=item.type))
            return frozenset(found)
        declared = self._declared(source)
        return frozenset({declared}) if declared is not None else SENSITIVE

    def declared_labels(self, source: EventSource) -> frozenset[str]:
        """The labels ``source`` declares, and only those.

        Unlike :meth:`labels` this never falls back to ``SENSITIVE``: a source nothing declares
        is not *known* health copy (rule 21), even though it fails closed for a clearance.
        """
        if source.type == ANY_TYPE and source.app is not None:
            manifest = self.manifests.get(source.app)
            emits = manifest.emits if manifest is not None else ()
            return frozenset(
                label
                for item in emits
                for label in self.declared_labels(EventSource(app=source.app, type=item.type))
            )
        declared = self._declared(source)
        return frozenset({declared}) if declared is not None else frozenset()

    def _declared(self, source: EventSource) -> str | None:
        """The one label ``source`` carries by declaration, or ``None`` when it declares none."""
        if source.owner_label is not None:
            return source.owner_label
        if source.type is None or source.type == ANY_TYPE:
            return None
        owned = self.owner_labels.get(source.type)
        if owned is not None:
            return owned
        manifest = self.manifests.get(source.app) if source.app is not None else None
        if manifest is not None:
            for declared in manifest.emits:
                if declared.type == source.type and declared.sensitivity is not None:
                    return declared.sensitivity.value
        return None

    def pairs(self, sources: Iterable[EventSource]) -> frozenset[Pair]:
        """Every ``(app, label)`` the sources carry, ``general`` included."""
        return frozenset((source.app, label) for source in sources for label in self.labels(source))

    def sensitivity(self, sources: Iterable[EventSource]) -> frozenset[str]:
        """The union of the sources' labels (what an engine must be cleared for)."""
        found: set[str] = set()
        for source in sources:
            found |= self.labels(source)
        return frozenset(found)


def entry_sources(entries: Mapping[str, Entry], ids: Iterable[str]) -> frozenset[EventSource]:
    """The sources of the entries ``ids`` name and of everything they link to, transitively.

    An id naming no entry, or an entry with no or an empty ``shaped_by`` record, contributes the
    unknown source: what PPMA cannot trace counts as sensitive.
    """
    found: set[EventSource] = set()
    seen: set[str] = set()
    todo = list(ids)
    while todo:
        entry_id = todo.pop()
        if entry_id in seen:
            continue
        seen.add(entry_id)
        entry = entries.get(entry_id)
        if entry is None or not entry.shaped_by:
            # Nothing traced (no record, or an empty one) is not nothing carried: fail closed.
            found.add(UNKNOWN_SOURCE)
            continue
        found.update(entry.shaped_by)
        todo.extend(link.to for link in entry.links)
    return frozenset(found)


def sorted_sources(entries: Mapping[str, Entry], ids: Iterable[str]) -> tuple[EventSource, ...]:
    """``entry_sources`` in a stable order, for an actor that carries them onto entries."""
    return tuple(
        sorted(
            entry_sources(entries, ids),
            key=lambda source: (source.app or "", source.type or "", source.owner_label or ""),
        )
    )


def flow_of(
    labeller: Labeller,
    entries: Mapping[str, Entry],
    *,
    bound: Iterable[str],
    woke: Iterable[str] = (),
    surface: Iterable[str] = (),
    also: Iterable[EventSource] = (),
) -> frozenset[Pair]:
    """The flow of something PPMA sends (ADR-0033 decision 3).

    The entries it is ``bound`` to (its ``about`` and premises) and the entries that ``woke``
    the decision; when it binds nothing, the whole ``surface`` the decision saw stands in.
    ``also`` adds sources no entry holds: the answers the decision saw, a plan's install-time flow.
    """
    ids = list(bound) or list(surface)
    return labeller.pairs((*entry_sources(entries, [*ids, *woke]), *also))


def active_sources(entries: Mapping[str, Entry]) -> frozenset[EventSource]:
    """The sources of every active entry and what they link to: both surfaces, as a model that
    is shown them whole sees them."""
    return entry_sources(entries, [e.entry_id for e in entries.values() if e.active])


def entry_labels(entries: Mapping[str, Entry], labeller: Labeller) -> dict[str, frozenset[str]]:
    """Each entry's labels: its own sources' and those of every entry it links to (#447).

    An entry stored before provenance was recorded, or with an empty record, carries every
    sensitive label, so it is never permitted.
    """
    return {
        entry_id: labeller.sensitivity(entry_sources(entries, [entry_id])) for entry_id in entries
    }


def permitted(
    labels: Mapping[str, frozenset[str]], allowed: frozenset[str]
) -> dict[str, frozenset[str]]:
    """The entries whose labels are all in ``allowed``, with those labels."""
    return {entry_id: found for entry_id, found in labels.items() if found <= allowed}


def kept_labels(kept: Mapping[str, frozenset[str]]) -> frozenset[str]:
    """The union of the labels of the entries a reduced view keeps."""
    return frozenset().union(*kept.values())


def withheld_of(
    shown: Sequence[str],
    labels: Mapping[str, frozenset[str]],
    kept: Mapping[str, frozenset[str]],
) -> Withheld:
    """What a reduced view of ``shown`` left out: the dropped entries and their labels."""
    dropped = [entry_id for entry_id in shown if entry_id not in kept]
    return Withheld(
        labels=tuple(sorted(frozenset().union(*(labels[entry_id] for entry_id in dropped)))),
        entries=tuple(sorted(dropped)),
    )
