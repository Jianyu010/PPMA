"""Guards the repo layout so new contributors can't silently drop or rename a component."""

import importlib

import pytest

# Mirrors ARCHITECTURE.md §2. Changing this list is an architecture change: update the doc
# (and add an ADR if a boundary moves) in the same PR.
COMPONENTS = [
    "ppma.api",
    "ppma.api.app",
    "ppma.api.auth",
    "ppma.api.demo",
    "ppma.api.sse",
    "ppma.runtime",
    "ppma.epistemic",
    "ppma.epistemic.calibration",
    "ppma.epistemic.commit",
    "ppma.epistemic.core",
    "ppma.epistemic.decisions",
    "ppma.epistemic.deliberation",
    "ppma.epistemic.expiry",
    "ppma.epistemic.gate",
    "ppma.epistemic.observations",
    "ppma.epistemic.records",
    "ppma.epistemic.triggers",
    "ppma.epistemic.views",
    "ppma.agents",
    "ppma.agents.sandbox",
    "ppma.agents.worker",
    "ppma.agents.staging",
    "ppma.persistence",
    "ppma.persistence.read",
    "ppma.persistence.write",
    "ppma.memory",
    "ppma.memory.categories",
    "ppma.memory.hub",
    "ppma.memory.item",
    "ppma.memory.mutations",
    "ppma.memory.observation",
    "ppma.memory.operations",
    "ppma.memory.policies",
    "ppma.memory.reducer",
    "ppma.memory.support",
    "ppma.memory.surface",
    "ppma.memory.surface_types",
    "ppma.memory.types",
    "ppma.memory.verbs",
    "ppma.runtime",
    "ppma.runtime.router",
    "ppma.runtime.lanes",
    "ppma.runtime.doorbell",
    "ppma.runtime.delivery",
    "ppma.runtime.activation",
    "ppma.runtime.demo",
    "ppma.runtime.demo_activity",
    "ppma.runtime.demo_clock",
    "ppma.runtime.demo_tap",
    "ppma.runtime.dispatches",
    "ppma.runtime.service",
    "ppma.gateway",
    "ppma.gateway.types",
    "ppma.gateway.models",
    "ppma.gateway.harness",
    "ppma.adapters",
    "ppma.adapters.models",
    "ppma.adapters.harnesses",
    "ppma.adapters.storage",
    "ppma.bootstrap",
    "ppma.cli",
]


@pytest.mark.parametrize("name", COMPONENTS)
def test_component_exists_and_states_its_responsibility(name: str) -> None:
    module = importlib.import_module(name)
    assert module.__doc__, f"{name} needs a docstring"
    assert module.__doc__.strip(), f"{name} needs a non-empty docstring"


def test_serve_help_exits_zero() -> None:
    from ppma.cli import main

    with pytest.raises(SystemExit) as exit_info:
        main(["serve", "--help"])
    assert exit_info.value.code == 0


def test_serve_unknown_profile_exits_two() -> None:
    from ppma.cli import main

    with pytest.raises(SystemExit) as exit_info:
        main(["serve", "--profile", "nope"])
    assert exit_info.value.code == 2
