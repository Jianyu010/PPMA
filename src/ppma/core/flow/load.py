"""Load a space's ``Labeller``: the manifests and the owner's labels (ADR-0033)."""

from ppma.core.commander.tools import load_manifests
from ppma.core.flow import state as flow_state
from ppma.core.flow.labels import Labeller
from ppma.storage.ports.read import StateReader


async def load_labeller(state: StateReader, space: str) -> Labeller:
    """The labeller of ``space`` as it stands now."""
    policy = await flow_state.load(state, space)
    return Labeller(await load_manifests(state), policy.owner_labels())
