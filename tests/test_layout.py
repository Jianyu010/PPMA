"""Guards the repo layout so new contributors can't silently drop or rename a component."""

import importlib
from pathlib import Path

import pytest

import ppma

# One directory per component (ARCHITECTURE.md §2.2, ADR-0023), plus the composition root and
# the command. Changing this is an architecture change: update the doc (and add an ADR if a
# boundary moves) in the same PR.
COMPONENT_PACKAGES = [
    "api",
    "bootstrap",
    "common",
    "core",
    "hyper_agent",
    "missions",
    "runtime",
    "storage",
]
TOP_LEVEL_FILES = ["__init__.py", "cli.py", "py.typed"]

# Mirrors ARCHITECTURE.md §3 and its code map.
COMPONENTS = [
    "ppma.api",
    "ppma.api.app",
    "ppma.api.auth",
    "ppma.api.demo",
    "ppma.api.sse",
    "ppma.runtime",
    "ppma.runtime.service",
    "ppma.runtime.lanes",
    "ppma.runtime.delivery",
    "ppma.runtime.dispatches",
    "ppma.runtime.ingress",
    "ppma.runtime.ingress.doorbell",
    "ppma.runtime.ingress.router",
    "ppma.runtime.ingress.sequencer",
    "ppma.runtime.timers",
    "ppma.runtime.timers.activation",
    "ppma.runtime.timers.scheduler",
    "ppma.runtime.demo",
    "ppma.runtime.demo.controller",
    "ppma.runtime.demo.clock",
    "ppma.runtime.demo.tap",
    "ppma.runtime.demo.activity",
    "ppma.runtime.demo.ids",
    "ppma.core",
    "ppma.core.core",
    "ppma.core.triggers",
    "ppma.core.decisions",
    "ppma.core.records",
    "ppma.core.observations",
    "ppma.core.deliberation",
    "ppma.core.gate",
    "ppma.core.calibration",
    "ppma.core.expiry",
    "ppma.core.commit",
    "ppma.core.views",
    "ppma.core.pipeline",
    "ppma.core.pipeline.intake",
    "ppma.core.pipeline.dispatch",
    "ppma.core.pipeline.pending",
    "ppma.core.pipeline.plans",
    "ppma.core.pipeline.sources",
    "ppma.core.pipeline.surface",
    "ppma.core.pipeline.timers",
    "ppma.core.pipeline.context_select",
    "ppma.core.pipeline.dispatch_scope",
    # Epistemic Core v0 (plan 2026-10-16): the surface, plug-ins, skeleton, asks and views
    "ppma.core.asking",
    "ppma.core.ingestor",
    "ppma.core.ingestor.answers",
    "ppma.core.ingestor.applying",
    "ppma.core.ingestor.batch",
    "ppma.core.ingestor.extract",
    "ppma.core.ingestor.gate",
    "ppma.core.ingestor.ingestor",
    "ppma.core.ingestor.jurisdiction",
    "ppma.core.ingestor.prompts",
    "ppma.core.ingestor.proposal",
    "ppma.core.ingestor.runner",
    "ppma.core.ingestor.surfaces",
    "ppma.core.ingestor.trim",
    "ppma.core.commander",
    "ppma.core.commander.answers",
    "ppma.core.commander.assemble",
    "ppma.core.commander.call",
    "ppma.core.commander.commander",
    "ppma.core.commander.exit_check",
    "ppma.core.commander.plan_ops",
    "ppma.core.commander.plan_timers",
    "ppma.core.commander.plans",
    "ppma.core.commander.prompts",
    "ppma.core.commander.proposal",
    "ppma.core.commander.tools",
    "ppma.core.commander.wakes",
    "ppma.core.commander.work",
    "ppma.core.v0",
    "ppma.core.v0.commits",
    "ppma.core.v0.events",
    "ppma.core.v0.imports",
    "ppma.core.v0.timers",
    "ppma.core.v0.wake",
    "ppma.core.views_v0",
    "ppma.core.surface",
    "ppma.core.surface.entry",
    "ppma.core.surface.primitives",
    "ppma.core.surface.verbs",
    "ppma.core.surface.verb_types",
    "ppma.core.surface.bindings",
    "ppma.core.surface.builtin_verbs",
    "ppma.core.surface.categories",
    "ppma.core.surface.render",
    "ppma.core.surface.chunking",
    "ppma.core.surface.size",
    "ppma.core.plugins",
    "ppma.core.plugins.records",
    "ppma.core.plugins.validate",
    "ppma.core.plugins.registry",
    "ppma.core.skeleton",
    "ppma.core.skeleton.nodes",
    "ppma.core.skeleton.links",
    "ppma.core.skeleton.explain",
    "ppma.core.memory",
    "ppma.core.memory.categories",
    "ppma.core.memory.hub",
    "ppma.core.memory.item",
    "ppma.core.memory.mutations",
    "ppma.core.memory.observation",
    "ppma.core.memory.operations",
    "ppma.core.memory.policies",
    "ppma.core.memory.reducer",
    "ppma.core.memory.support",
    "ppma.core.memory.surface",
    "ppma.core.memory.surface_types",
    "ppma.core.memory.types",
    "ppma.core.memory.verbs",
    "ppma.missions",
    "ppma.missions.sandbox",
    "ppma.missions.worker",
    "ppma.missions.staging",
    "ppma.storage",
    "ppma.storage.ports",
    "ppma.storage.ports.read",
    "ppma.storage.ports.write",
    "ppma.storage.adapters",
    "ppma.storage.adapters.memory",
    "ppma.storage.adapters.sqlite",
    "ppma.hyper_agent",
    "ppma.hyper_agent.ports",
    "ppma.hyper_agent.ports.types",
    "ppma.hyper_agent.ports.models",
    "ppma.hyper_agent.ports.harness",
    "ppma.hyper_agent.ports.errors",
    "ppma.hyper_agent.adapters",
    "ppma.hyper_agent.adapters.models",
    "ppma.hyper_agent.adapters.models.demo",
    "ppma.hyper_agent.adapters.harnesses",
    "ppma.hyper_agent.adapters.replay",
    "ppma.hyper_agent.ports.ask",
    "ppma.hyper_agent.adapters.agents",
    "ppma.hyper_agent.adapters.agents.fake",
    "ppma.hyper_agent.adapters.agents.claude_code",
    "ppma.hyper_agent.adapters.agents.openai_compat",
    "ppma.hyper_agent.adapters.agents.replay",
    "ppma.hyper_agent.adapters.agents.routing",
    "ppma.hyper_agent.adapters.harnesses.ask",
    "ppma.common",
    "ppma.bootstrap",
    "ppma.bootstrap.demo_config",
    "ppma.bootstrap.v0",
    "ppma.cli",
]


def test_one_directory_per_component() -> None:
    root = Path(ppma.__file__).parent
    packages = sorted(p.name for p in root.iterdir() if p.is_dir() and p.name != "__pycache__")
    assert packages == COMPONENT_PACKAGES
    files = sorted(p.name for p in root.iterdir() if p.is_file())
    assert files == TOP_LEVEL_FILES


def test_tests_mirror_the_components() -> None:
    tests = Path(__file__).parent
    for name in COMPONENT_PACKAGES:
        if name == "common":  # empty until #152
            continue
        assert (tests / name).is_dir(), f"tests/{name}/ should mirror src/ppma/{name}/"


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
