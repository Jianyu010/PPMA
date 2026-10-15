"""Categories: the ten built-in nouns and how they are shown to the model (spec §7.3, plan §4.4).

A category is data: its description is what extract and jurisdiction read; the identity hint
helps jurisdiction match an existing entry (it is not a merge rule); the default tier places
new entries. Suites add namespaced categories in the same shape (spec §12).
"""

from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict

from ppma.core.surface.entry import JsonValue, Tier


class Category(BaseModel):
    """One category: what the model reads and how its entries sit on the surface."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    identity_hint: tuple[str, ...]
    default_tier: Tier | None
    data_fields: tuple[str, ...] = ()
    extraction_hints: str = ""
    threshold: float | None = None
    own_call: bool = False
    namespace: str | None = None

    @property
    def one_line(self) -> str:
        """The first sentence of the description (the gate's view)."""
        head, sep, _ = self.description.partition(". ")
        return head + "." if sep else self.description


BUILTIN_CATEGORIES: tuple[Category, ...] = (
    Category(
        name="fact",
        description=(
            "The current value of something in the user's world: a measurement, status, setting "
            "or attribute. It has one value now and can change. *Weight 78.4 kg; lives in "
            "Berlin.* Not something that happened (`episode`) or a target (`goal`)."
        ),
        identity_hint=("subject", "attribute"),
        default_tier=None,
    ),
    Category(
        name="goal",
        description=(
            "An aim with a measure and a target, usually set in the app that owns it or by the "
            "user. *70 kg by Dec 31; B+ in physics.* Not a scheduled obligation (`commitment`) "
            "or a liking without a measure (`preference`)."
        ),
        identity_hint=("owner", "source", "goal_id"),
        default_tier=Tier.PROFILE,
    ),
    Category(
        name="preference",
        description=(
            "What the user wants or likes better, stated by the user or shown by repeated "
            "choices between options. *Prefers morning runs; avoids meetings before 10.* Not "
            "what the user merely tends to do (`pattern`)."
        ),
        identity_hint=("person", "dimension", "context"),
        default_tier=Tier.PROFILE,
    ),
    Category(
        name="pattern",
        description=(
            "A regularity in what the user actually does, seen across many occurrences. *Runs "
            "Mon–Sat around 07:00; reviews the night before quizzes.* Not a stated wish "  # noqa: RUF001  # spec §7.3 verbatim
            "(`preference`) or one occurrence (`episode`)."
        ),
        identity_hint=("subject", "behaviour", "context"),
        default_tier=Tier.PROFILE,
    ),
    Category(
        name="relation",
        description=(
            "A lasting link between the user and a person, place or thing, or between two of "
            "them. *Alex is a tennis partner; Lin is the lab partner.*"
        ),
        identity_hint=("subject", "relation", "object"),
        default_tier=Tier.PROFILE,
    ),
    Category(
        name="commitment",
        description=(
            "Something the user or PPMA is obliged to do or attend, with a time. *Tennis with "
            "Alex Sat 14:00; problem set due Fri.* Not an aim (`goal`) or something already done "
            "(`episode`)."
        ),
        identity_hint=("owner", "what"),
        default_tier=Tier.SITUATION,
    ),
    Category(
        name="episode",
        description=(
            "Something that happened, at a time. *An over-target lunch; a heart-rhythm anomaly "
            "at 02:14; a failed quiz.* Not a current value (`fact`) or a regularity (`pattern`)."
        ),
        identity_hint=("source", "occurrence"),
        default_tier=Tier.SITUATION,
    ),
    Category(
        name="decision",
        description=(
            "A settled choice between options, with its reason, that later reasoning should "
            "build on rather than reopen. *Saturday tennis chosen over Sunday; elective Physics "
            "201 chosen.* Not the act itself (`episode`) or what it schedules (`commitment`)."
        ),
        identity_hint=("owner", "question"),
        default_tier=Tier.SITUATION,
    ),
    Category(
        name="procedure",
        description=(
            "How to act: when something happens, do or check something, possibly across apps. "
            "*On a third over-target meal in a week, ask for the energy gap and plan recovery "
            "runs.* Not what the user does (`pattern`)."
        ),
        identity_hint=("trigger", "action"),
        default_tier=Tier.PROFILE,
    ),
    Category(
        name="concept",
        description=(
            "A piece of knowledge the user is learning or working with, independent of the "
            "user's own state. *Gauss's law; aerobic endurance; the thesis's main argument.*"
        ),
        identity_hint=("name",),
        default_tier=Tier.PROFILE,
    ),
)
"""The ten of spec §7.3, in that order; ``fact``'s tier is per entry (falls back to situation)."""


def by_name(categories: Iterable[Category]) -> dict[str, Category]:
    """Index categories by name (the map ``apply_verb`` and the registry work with)."""
    return {category.name: category for category in categories}


def render_categories(categories: Iterable[Category], *, full: bool) -> list[dict[str, JsonValue]]:
    """The CATEGORIES block: name + one line (gate) or full description (extract, jurisdiction)."""
    rendered: list[dict[str, JsonValue]] = []
    for category in categories:
        if not full:
            rendered.append({"name": category.name, "description": category.one_line})
            continue
        item: dict[str, JsonValue] = {
            "name": category.name,
            "tier": category.default_tier.value if category.default_tier else "per entry",
            "description": category.description,
            "identity_hint": list(category.identity_hint),
        }
        if category.data_fields:
            item["data_fields"] = list(category.data_fields)
        if category.extraction_hints:
            item["extraction_hints"] = category.extraction_hints
        rendered.append(item)
    return rendered
