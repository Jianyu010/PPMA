"""The built-in nine verbs as data (spec §7.2, plan §4.3): fixed names, args in the model's words.

Each verb composes the primitives with ``$`` bindings (``verb_types.Effect``). A verb that creates
an entry from a bound record derives the entry's origin from the record (``apply_verb``); one
without a record creates an inferred entry.
"""

from ppma.core.surface.verb_types import ArgSpec, ArgType, Effect, Verb


def _arg(name: str, type_: ArgType, description: str, *, required: bool = True) -> ArgSpec:
    return ArgSpec(name=name, type=type_, required=required, description=description)


_ENTRY = _arg("entry", "entry_id", "The id of the entry, exactly as shown.")
_RECORD = _arg("record", "record", "The index of the record in RECORDS (0-based).")
_RECORD_OPTIONAL = _arg(
    "record",
    "record",
    "The index of the record in RECORDS (0-based) that supports this, if any.",
    required=False,
)
_CONFIDENCE = _arg("confidence", "number", "How sure PPMA should be, 0 to 1.")
_CONFIDENCE_OPTIONAL = _arg(
    "confidence", "number", "The new confidence, 0 to 1, if it should change.", required=False
)
_TEXT = _arg("text", "string", "One line a person could read.")
_TEXT_OPTIONAL = _arg(
    "text", "string", "One line a person could read; defaults to the record's text.", required=False
)
_DATA = _arg(
    "data",
    "object",
    "The structured data that matters, per the category; defaults to the record's.",
    required=False,
)
_CATEGORY = _arg(
    "category", "category", "A category from CATEGORIES; defaults to the record's.", required=False
)
_TIER = _arg(
    "tier", "tier", "profile or situation; only to override the category's default.", required=False
)
_TIER_REASON = _arg("tier_reason", "string", "Why the tier is overridden.", required=False)
_UNTIL = _arg(
    "until",
    "time",
    "Situations only: when it will probably stop mattering (ISO 8601 with timezone).",
    required=False,
)
_LINKS = _arg(
    "links",
    "links",
    'Links to existing entries: [{"kind": kind, "to": entry id}]; kinds: evidence_for, '
    "derived_from, about, contradicts, part_of.",
    required=False,
)
_REASON = _arg("reason", "string", "Why, in one line.")

_SET_UNTIL = Effect(
    primitive="set_until", args={"entry_id": "$entry", "until": "$until"}, when="$until"
)
_NEW_FROM_RECORD = Effect(
    primitive="add_evidence", args={"entry_id": "$new", "summary": "$record.text"}, when="$record"
)

OBSERVE = Verb(
    name="observe",
    description=(
        "Admit a new entry from a record. Use when nothing on either surface already says this."
    ),
    args=(
        _RECORD,
        _CONFIDENCE,
        _CATEGORY,
        _TEXT_OPTIONAL,
        _DATA,
        _TIER,
        _TIER_REASON,
        _UNTIL,
        _LINKS,
    ),
    effects=(
        Effect(
            primitive="create_entry",
            args={
                "category": "$category|$record.category",
                "text": "$text|$record.text",
                "data": "$data|$record.data",
                "confidence": "$confidence",
                "tier": "$tier",
                "tier_reason": "$tier_reason",
                "until": "$until",
                "links": "$links",
            },
        ),
        Effect(primitive="add_evidence", args={"entry_id": "$new", "summary": "$record.text"}),
    ),
)

REINFORCE = Verb(
    name="reinforce",
    description=(
        "This is more evidence for an existing entry. Optionally adjust its confidence or "
        "move its until."
    ),
    args=(
        _ENTRY,
        _RECORD_OPTIONAL,
        ArgSpec(
            name="summary",
            type="string",
            required=False,
            description="What the evidence says, in one line; defaults to the record's text.",
        ),
        _CONFIDENCE_OPTIONAL,
        _UNTIL,
    ),
    preconditions=("active:$entry",),
    effects=(
        Effect(
            primitive="add_evidence",
            args={
                "entry_id": "$entry",
                "summary": "$summary|$record.text|$application.reason|reinforced",
            },
        ),
        Effect(
            primitive="set_confidence",
            args={"entry_id": "$entry", "value": "$confidence"},
            when="$confidence",
        ),
        _SET_UNTIL,
    ),
)

REPLACE = Verb(
    name="replace",
    description=(
        "A situation's current value changed: overwrite the entry's claim in place. For a "
        "lasting (profile) change use supersede."
    ),
    args=(_ENTRY, _TEXT, _DATA, _RECORD_OPTIONAL, _UNTIL),
    preconditions=("active:$entry", "situation:$entry"),
    effects=(
        Effect(
            primitive="set_claim",
            args={"entry_id": "$entry", "text": "$text", "data": "$data|$record.data"},
        ),
        Effect(
            primitive="add_evidence",
            args={"entry_id": "$entry", "summary": "$record.text|$text"},
        ),
        _SET_UNTIL,
    ),
)

SUPERSEDE = Verb(
    name="supersede",
    description=(
        "The entry is replaced by a new one; the old stays in history, retired and linked. Use "
        "for a profile change (a goal, preference or relation that changed)."
    ),
    args=(
        _ENTRY,
        _TEXT,
        _CONFIDENCE,
        _DATA,
        _CATEGORY,
        _TIER,
        _UNTIL,
        _RECORD_OPTIONAL,
    ),
    preconditions=("active:$entry",),
    effects=(
        Effect(
            primitive="create_entry",
            args={
                "category": "$category|$entry.category",
                "text": "$text",
                "data": "$data|$record.data",
                "confidence": "$confidence",
                "tier": "$tier|$entry.tier",
                "until": "$until",
            },
        ),
        _NEW_FROM_RECORD,
        Effect(
            primitive="retire",
            args={
                "entry_id": "$entry",
                "reason": "$application.reason|superseded",
                "replaced_by": "$new",
            },
        ),
        Effect(
            primitive="add_link", args={"entry_id": "$new", "kind": "derived_from", "to": "$entry"}
        ),
    ),
)

CONTRADICT = Verb(
    name="contradict",
    description=(
        "This conflicts with the entry. Keep both: a new entry linked contradicts, for later "
        "evidence to settle."
    ),
    args=(_ENTRY, _TEXT, _CONFIDENCE, _DATA, _RECORD_OPTIONAL, _UNTIL),
    preconditions=("active:$entry",),
    effects=(
        Effect(
            primitive="create_entry",
            args={
                "category": "$entry.category",
                "text": "$text",
                "data": "$data|$record.data",
                "confidence": "$confidence",
                "tier": "$entry.tier",
                "until": "$until",
            },
        ),
        _NEW_FROM_RECORD,
        Effect(
            primitive="add_link", args={"entry_id": "$new", "kind": "contradicts", "to": "$entry"}
        ),
        Effect(
            primitive="add_link", args={"entry_id": "$entry", "kind": "contradicts", "to": "$new"}
        ),
    ),
)

PROMOTE = Verb(
    name="promote",
    description=(
        "The entry is now trusted: set its confidence (e.g. so it reaches the external "
        "surface); optionally change its tier."
    ),
    args=(
        _ENTRY,
        _CONFIDENCE,
        _TIER,
        ArgSpec(name="reason", type="string", required=False, description="Why, in one line."),
    ),
    preconditions=("active:$entry",),
    effects=(
        Effect(primitive="set_confidence", args={"entry_id": "$entry", "value": "$confidence"}),
        Effect(
            primitive="set_tier",
            args={"entry_id": "$entry", "tier": "$tier", "reason": "$reason|$application.reason"},
            when="$tier",
        ),
    ),
)

LINK = Verb(
    name="link",
    description="Two entries are related: add a typed link from one to the other.",
    args=(
        _ENTRY,
        ArgSpec(
            name="kind",
            type="string",
            description="evidence_for, derived_from, about, contradicts or part_of.",
        ),
        ArgSpec(name="to", type="entry_id", description="The id of the entry linked to."),
    ),
    preconditions=("active:$entry", "exists:$to"),
    effects=(
        Effect(primitive="add_link", args={"entry_id": "$entry", "kind": "$kind", "to": "$to"}),
    ),
)

RESOLVE = Verb(
    name="resolve",
    description="The situation is settled or done: it leaves the surfaces (kept in history).",
    args=(_ENTRY, _REASON),
    preconditions=("active:$entry",),
    effects=(Effect(primitive="retire", args={"entry_id": "$entry", "reason": "$reason"}),),
)

DEACTIVATE = Verb(
    name="deactivate",
    description="The entry no longer matters: it leaves the surfaces (kept in history).",
    args=(_ENTRY, _REASON),
    preconditions=("active:$entry",),
    effects=(Effect(primitive="retire", args={"entry_id": "$entry", "reason": "$reason"}),),
)

BUILTIN_VERBS: tuple[Verb, ...] = (
    OBSERVE,
    REINFORCE,
    REPLACE,
    SUPERSEDE,
    CONTRADICT,
    PROMOTE,
    LINK,
    RESOLVE,
    DEACTIVATE,
)
"""The nine verbs of spec §7.2, in that order."""
