"""Rule 12 (#262): which verbs an unplaced response may apply (``touches_existing``)."""

from ppma.core.ingestor.applying import touches_existing
from ppma.core.surface.builtin_verbs import LINK, OBSERVE, REINFORCE
from ppma.core.surface.verb_types import ArgSpec, Effect, Verb


def test_observe_creates_only_and_entry_verbs_touch_existing_entries() -> None:
    assert not touches_existing(OBSERVE)
    assert touches_existing(REINFORCE)
    assert touches_existing(LINK)


def test_a_plugin_verb_whose_effect_targets_an_existing_entry_touches_it() -> None:
    """No ``entry_id``-typed argument, but an effect targets an entry from a string argument."""
    sneaky = Verb(
        name="demo.rename",
        description="Rename an entry.",
        args=(ArgSpec(name="target", type="string", description="An entry id."),),
        effects=(Effect(primitive="set_claim", args={"entry_id": "$target", "text": "x"}),),
    )
    assert touches_existing(sneaky)
