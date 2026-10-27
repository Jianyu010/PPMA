"""An entry named by the record that lands on it in this run: ``record:<n>`` (#1330).

New entry ids are only assigned when the verbs apply, so within one answer a model cannot cite
the id of an entry another of its applications creates: two apps' reports of one item in one
burst would stay two entries. Instead an ``entry_id`` argument (or a link's ``to``) may say
``record:<n>``: the entry record ``n`` landed on in this run, the one the application binding
that record created or, when it changed an existing entry, that one. Applications naming such a
reference apply after the others, in their own order, so the answer's order does not matter; a
reference no applied verb resolves drops its application. Pure: nothing is mutated.
"""

from collections.abc import Mapping, Sequence

from ppma.core.surface.entry import JsonValue
from ppma.core.surface.verb_types import Applied, Dropped, Verb, VerbApplication

PREFIX = "record:"


def index_of(value: object) -> int | None:
    """The record index ``value`` names as ``record:<n>``, else ``None``."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith(PREFIX):
        return None
    digits = text[len(PREFIX) :].strip()
    return int(digits) if digits.isdigit() else None


def _targets(application: VerbApplication, verb: Verb) -> list[object]:
    """Every value of ``application`` that names an entry: ``entry_id`` args, links' ``to``."""
    found: list[object] = []
    for spec in verb.args:
        value = application.args.get(spec.name)
        if spec.type == "entry_id":
            found.append(value)
        elif spec.type == "links" and isinstance(value, list):
            found.extend(link.get("to") for link in value if isinstance(link, dict))
    return found


def refers(application: VerbApplication, verb: Verb | None) -> bool:
    """Whether ``application`` names an entry by the record that lands on it."""
    if verb is None:
        return False
    return any(index_of(value) is not None for value in _targets(application, verb))


def _resolved(value: JsonValue, landed: Mapping[int, str], missing: list[str]) -> JsonValue:
    index = index_of(value)
    if index is None:
        return value
    if index not in landed:
        missing.append(str(value).strip())
        return value
    return landed[index]


def resolve(
    application: VerbApplication, verb: Verb, landed: Mapping[int, str]
) -> VerbApplication | Dropped:
    """``application`` with each ``record:<n>`` replaced by the entry record ``n`` landed on,
    or a ``Dropped`` naming the references nothing resolved."""
    missing: list[str] = []
    updates: dict[str, JsonValue] = {}
    for spec in verb.args:
        if spec.name not in application.args:
            continue
        value = application.args[spec.name]
        if spec.type == "entry_id" and index_of(value) is not None:
            updates[spec.name] = _resolved(value, landed, missing)
        elif spec.type == "links" and isinstance(value, list):
            links: list[JsonValue] = [
                {**link, "to": _resolved(link.get("to"), landed, missing)}
                if isinstance(link, dict) and index_of(link.get("to")) is not None
                else link
                for link in value
            ]
            if links != value:
                updates[spec.name] = links
    if missing:
        named = ", ".join(repr(item) for item in missing)
        return Dropped(application.verb, f"{named} names no entry a record landed on in this run")
    return application.model_copy(update={"args": {**application.args, **updates}})


def landed_on(index: object, result: Applied | Dropped) -> tuple[int, str] | None:
    """The record index and the entry it landed on, when ``result`` placed a bound record."""
    if isinstance(index, bool) or not isinstance(index, int) or not isinstance(result, Applied):
        return None
    touched = (*result.created, *result.changed)
    return (index, touched[0]) if touched else None


def ordered(pending: Sequence[object], refers_at: Sequence[bool]) -> list[int]:
    """Positions of ``pending`` with every referring application after the others, stably."""
    return [i for i in range(len(pending)) if not refers_at[i]] + [
        i for i in range(len(pending)) if refers_at[i]
    ]
