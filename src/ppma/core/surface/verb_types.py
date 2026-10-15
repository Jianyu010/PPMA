"""Verbs as data: the shapes a verb, its arguments and one application are made of (plan §4.3).

A verb is a name, a description the model reads, typed arguments, preconditions and its effect as
a list of primitive calls whose arguments are filled from the model's ``args``. The built-in nine
live in ``builtin_verbs``; suites add namespaced verbs in the same shape (spec §12).
``ExtractRecord`` is the record shape jurisdiction binds a ``record`` argument to.
"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ppma.core.surface.entry import JsonValue

type ArgType = Literal[
    "entry_id", "record", "string", "number", "object", "time", "tier", "links", "category"
]
"""The types a verb argument may have; ``bindings.coerce`` checks and converts each."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class ArgSpec(_Frozen):
    """One argument of a verb, in the model's words."""

    name: str
    type: ArgType
    required: bool = True
    description: str


class Effect(_Frozen):
    """One primitive call. Argument values are literals or ``$`` bindings (``bindings``).

    ``$name`` binds a verb argument; ``$new`` the entry created earlier in the same verb;
    ``$record.text`` (``.data``, ``.category``) a field of the bound record; ``$entry.category``
    (``.text``, ``.data``, ``.tier``, ``.until``, ``.confidence``) a field of the entry an
    ``entry_id`` argument names; ``$application.reason`` the application's reason. ``a|b|c`` takes
    the first alternative that is not null (a non-``$`` alternative is a literal). ``when`` names a
    binding that must be non-null for the effect to apply (an optional effect).
    """

    primitive: str
    args: dict[str, JsonValue] = Field(default_factory=dict)
    when: str | None = None


class Verb(_Frozen):
    """A verb: what the model reads, what it may pass, and what it does to entries."""

    name: str
    description: str
    args: tuple[ArgSpec, ...] = ()
    preconditions: tuple[str, ...] = ()
    effects: tuple[Effect, ...]
    namespace: str | None = None

    def arg(self, name: str) -> ArgSpec | None:
        """The spec of argument ``name``, if the verb declares it."""
        return next((spec for spec in self.args if spec.name == name), None)

    @property
    def record_arg(self) -> ArgSpec | None:
        """The argument that binds a record (the first of type ``record``), if any."""
        return next((spec for spec in self.args if spec.type == "record"), None)


class VerbApplication(_Frozen):
    """One verb application as the model answered it."""

    verb: str
    args: dict[str, JsonValue] = Field(default_factory=dict)
    reason: str = ""


@dataclass(frozen=True)
class Applied:
    """A verb that applied: the entries it created and changed."""

    verb: str
    created: tuple[str, ...]
    changed: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class Dropped:
    """A verb application that did not apply; the entries are untouched."""

    verb: str
    reason: str


class ExtractRecord(_Frozen):
    """One record extract produced; what a ``record`` argument binds to (plan §7, §12 dev. 1)."""

    category: str
    text: str
    data: dict[str, JsonValue] = Field(default_factory=dict)
    asserted: bool = False
    event_id: str | None = None
