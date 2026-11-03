"""Guards the repo layout so new contributors can't silently drop or rename a component."""

import importlib
import json
import tomllib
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
    "ppma.api.apps",
    "ppma.api.auth",
    "ppma.api.local",
    "ppma.api.imports",
    "ppma.api.gui",
    "ppma.api.sse",
    "ppma.runtime",
    "ppma.runtime.service",
    "ppma.runtime.lanes",
    "ppma.runtime.delivery",
    "ppma.runtime.dispatches",
    "ppma.runtime.ingress",
    "ppma.runtime.ingress.doorbell",
    "ppma.runtime.ingress.router",
    "ppma.runtime.timers",
    "ppma.runtime.timers.activation",
    "ppma.runtime.timers.scheduler",
    "ppma.runtime.timers.backup",
    "ppma.runtime.observe",
    "ppma.runtime.observe.tap",
    "ppma.runtime.observe.activity",
    "ppma.runtime.observe.owed",
    "ppma.core",
    "ppma.core.core",
    "ppma.core.triggers",
    "ppma.core.decisions",
    "ppma.core.records",
    "ppma.core.observations",
    "ppma.core.calibration",
    "ppma.core.expiry",
    "ppma.core.commit",
    "ppma.core.views",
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
    "ppma.core.ingestor.liveness",
    "ppma.core.ingestor.prompts",
    "ppma.core.ingestor.proposal",
    "ppma.core.ingestor.runner",
    "ppma.core.ingestor.surfaces",
    "ppma.core.ingestor.trim",
    "ppma.core.ingestor.trim_slices",
    "ppma.core.commander",
    "ppma.core.commander.answers",
    "ppma.core.commander.assemble",
    "ppma.core.commander.call",
    "ppma.core.commander.commander",
    "ppma.core.commander.exit_check",
    "ppma.core.commander.plan_check",
    "ppma.core.commander.plan_ops",
    "ppma.core.commander.plan_timers",
    "ppma.core.commander.plans",
    "ppma.core.commander.prompts",
    "ppma.core.commander.proposal",
    "ppma.core.commander.tools",
    "ppma.core.commander.wakes",
    "ppma.core.commander.work",
    "ppma.core.mission_control.framing",
    "ppma.core.facade",
    "ppma.core.facade.commits",
    "ppma.core.facade.events",
    "ppma.core.facade.imports",
    "ppma.core.facade.timers",
    "ppma.core.facade.wake",
    "ppma.core.facade.catch_up",
    "ppma.core.facade.recovery",
    "ppma.core.surface",
    "ppma.core.surface.entry",
    "ppma.core.surface.primitives",
    "ppma.core.surface.verbs",
    "ppma.core.surface.verb_types",
    "ppma.core.surface.bindings",
    "ppma.core.surface.builtin_verbs",
    "ppma.core.surface.categories",
    "ppma.core.surface.render",
    "ppma.core.surface.layout",
    "ppma.core.surface.chunking",
    "ppma.core.surface.size",
    "ppma.core.surface.menu",
    "ppma.core.retrieval",
    "ppma.core.retrieval.types",
    "ppma.core.retrieval.search",
    "ppma.core.retrieval.lookup",
    "ppma.core.plugins",
    "ppma.core.plugins.records",
    "ppma.core.plugins.validate",
    "ppma.core.plugins.registry",
    "ppma.core.skeleton",
    "ppma.core.skeleton.nodes",
    "ppma.core.skeleton.links",
    "ppma.core.skeleton.explain",
    "ppma.missions",
    "ppma.missions.sandbox",
    "ppma.missions.worker",
    "ppma.missions.staging",
    "ppma.storage",
    "ppma.storage.ports",
    "ppma.storage.ports.read",
    "ppma.storage.ports.write",
    "ppma.storage.ports.backup",
    "ppma.storage.adapters",
    "ppma.storage.adapters.memory",
    "ppma.storage.adapters.sqlite",
    "ppma.storage.adapters.files",
    "ppma.storage.adapters.backup",
    "ppma.hyper_agent",
    "ppma.hyper_agent.ports",
    "ppma.hyper_agent.ports.types",
    "ppma.hyper_agent.ports.harness",
    "ppma.hyper_agent.ports.errors",
    "ppma.hyper_agent.ports.mission",
    "ppma.hyper_agent.adapters",
    "ppma.hyper_agent.adapters.harnesses",
    "ppma.hyper_agent.adapters.replay",
    "ppma.hyper_agent.ports.ask",
    "ppma.hyper_agent.adapters.agents",
    "ppma.hyper_agent.adapters.agents.fake",
    "ppma.hyper_agent.adapters.agents.claude_code",
    "ppma.hyper_agent.adapters.agents.openai_compat",
    "ppma.hyper_agent.adapters.agents.llm_client",
    "ppma.hyper_agent.adapters.agents.replay",
    "ppma.hyper_agent.adapters.agents.routing",
    "ppma.hyper_agent.adapters.harnesses.ask",
    "ppma.common",
    "ppma.bootstrap",
    "ppma.bootstrap.suite_guide",
    "ppma.bootstrap.data_dir",
    "ppma.bootstrap.backups",
    "ppma.bootstrap.wiring",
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


def test_version_prints_the_build(capsys: pytest.CaptureFixture[str]) -> None:
    from ppma.cli import main
    from ppma.common.version import build_version

    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"ppma {build_version()}"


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


def test_every_published_package_carries_apache_2_0_license() -> None:
    repo = Path(__file__).resolve().parent.parent
    root_license = (repo / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in root_license
    assert "Version 2.0, January 2004" in root_license
    assert "Copyright 2026 Jianyu Long" in root_license

    pyprojects = [
        repo / "pyproject.toml",
        repo / "contracts" / "pyproject.toml",
        repo / "conformance" / "pyproject.toml",
        repo / "bridge" / "pyproject.toml",
        *sorted((repo / "connectors").glob("*/pyproject.toml")),
    ]
    for pyproject in pyprojects:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        assert data["project"]["license"] == "Apache-2.0", f"{pyproject} must declare Apache-2.0"
        pkg_license = pyproject.parent / "LICENSE"
        assert pkg_license.is_file(), f"{pyproject.parent} needs a LICENSE copy for wheel/sdist"
        assert pkg_license.read_text(encoding="utf-8") == root_license

    ts_package = repo / "contracts" / "ts" / "package.json"
    ts_data = json.loads(ts_package.read_text(encoding="utf-8"))
    assert ts_data["license"] == "Apache-2.0"
    assert "LICENSE" in ts_data["files"]
    assert (ts_package.parent / "LICENSE").read_text(encoding="utf-8") == root_license

