"""The profiling port itself (#1530 §5-§7, §10): no I/O, no configuration, a closed vocabulary.

What is tested here is the *port* every component is allowed to depend on: the value types, the
fixed enumerations, the OFF fast path, and the two rules that keep the log bounded — a span name
is one of a fixed list, and a record may carry no payload. The host that actually collects (spans,
rollups, generations, disk) is ``tests/bootstrap/test_profiling.py``.

The last tests are static: they read the tree instead of calling it, because the property they
guard (``common`` imports nothing; every emitted name is a known name) cannot be observed at run
time from inside one test process.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from ppma.common.profiling import (
    NO_PROFILING,
    NULL_PROFILER,
    NULL_SCOPE,
    SPAN_NAMES,
    Component,
    ProfileScope,
    ProfilingWiring,
    TraceScope,
    UsageMode,
    UsageObservation,
    UsageSource,
    UsageStatus,
)
from tests.profiling_support import RecordingProfiler

SOURCE = Path(__file__).resolve().parents[2] / "src" / "ppma"
PORT = SOURCE / "common" / "profiling.py"

STAGES = frozenset(
    {
        "runtime",
        "core",
        "ingest",
        "commander",
        "model",
        "engine",
        "missions",
        "mission_host",
        "dispatch",
    }
)


def _callee(node: ast.expr) -> str | None:
    """The name a call site used: ``span``, ``trace``, ``detached_root`` or a record builder."""
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return None


def _bindings(tree: ast.Module) -> dict[str, list[str]]:
    """Every string a module-level or function-level ``name = "…"`` binds, conditionals included."""
    bound: dict[str, list[str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if isinstance(target, ast.Name):
            literals = _literals(node.value)
            if literals:
                bound.setdefault(target.id, []).extend(literals)
    return bound


def _literals(node: ast.expr) -> list[str]:
    """String literals of an expression, following both arms of a conditional."""
    found: list[str] = []
    pending = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, ast.Constant) and isinstance(current.value, str):
            found.append(current.value)
        elif isinstance(current, ast.IfExp):
            pending.extend((current.body, current.orelse))
    return found


def _strings(node: ast.Call, bound: dict[str, list[str]]) -> list[str]:
    """Every span-name-shaped literal in a call, resolving a Name bound to one."""
    found: list[str] = []
    pending: list[ast.expr] = [*node.args, *(keyword.value for keyword in node.keywords)]
    while pending:
        current = pending.pop()
        if isinstance(current, ast.IfExp):
            pending.extend((current.body, current.orelse))
        elif isinstance(current, ast.Name):
            found.extend(bound.get(current.id, []))
        else:
            found.extend(_literals(current))
    return [
        name
        for name in found
        if re.fullmatch(r"[a-z][a-z_]*(\.[a-z][a-z_]*)+", name) and name.split(".", 1)[0] in STAGES
    ]


def test_the_port_module_imports_nothing_from_ppma() -> None:
    """``common`` is the bottom layer: importing the port may not couple it to a component."""
    tree = ast.parse(PORT.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.append(node.module)
    assert not [name for name in imported if name.split(".")[0] == "ppma"]
    # And no host machinery: this module must stay values, Protocols and enumerations.
    assert not {"asyncio", "logging", "os", "threading", "time", "pathlib", "json"} & set(imported)


def test_the_fixed_enumerations_are_closed_vocabularies() -> None:
    """A record never carries a dynamic component, mode, source or status (#1530 §6, §7)."""
    assert set(Component) == {
        Component.RUNTIME,
        Component.CORE,
        Component.INGESTOR,
        Component.COMMANDER,
        Component.HYPER_AGENT,
        Component.MISSIONS,
        Component.HOST,
        Component.DISPATCH,
        Component.API,
    }
    assert {str(mode) for mode in UsageMode} == {"live", "local_live", "replay", "unknown"}
    assert {str(source) for source in UsageSource} == {
        "provider",
        "adapter_aggregate",
        "external_aggregate",
    }
    assert {str(status) for status in UsageStatus} == {"reported", "partial", "unknown"}


def test_every_span_name_is_a_fixed_name_of_the_one_shape() -> None:
    """``<stage>.<step>`` only: a task, mission, model or user id can never be a span name."""
    assert len(SPAN_NAMES) == 44
    for name in SPAN_NAMES:
        assert re.fullmatch(r"[a-z][a-z_]*(\.[a-z][a-z_]*)+", name), name
        assert name.split(".", 1)[0] in STAGES, name


def test_every_span_literal_in_the_tree_is_a_declared_name() -> None:
    """A typo would be silently dropped at run time, so the tree is read instead (#1530 §7).

    Only literals passed to a profiling call count: ``core.keep`` is a surface verb and
    ``ingest.batch_extract`` a task kind, and neither is a span name.
    """
    used: dict[str, str] = {}
    for path in sorted(SOURCE.rglob("*.py")):
        if path == PORT:
            continue
        relative = str(path.relative_to(SOURCE))
        tree = ast.parse(path.read_text(encoding="utf-8"))
        bound = _bindings(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            calls = {"span", "trace", "detached_root", "span_end", "trace_start"}
            if _callee(node.func) not in calls:
                continue
            for literal in _strings(node, bound):
                used.setdefault(literal, relative)
    assert {name: where for name, where in used.items() if name not in SPAN_NAMES} == {}
    # A declared name nothing emits would be a promise the tree does not keep. One exception is
    # deliberate and documented: ``missions.checkout`` names a staging step whose only caller is
    # its own test, so it stays in the vocabulary without a production site (spec §7).
    assert sorted(SPAN_NAMES - set(used)) == ["missions.checkout"]
    assert len(used) == len(SPAN_NAMES) - 1


def test_a_usage_observation_is_immutable_and_unknown_by_default() -> None:
    """A default is not a measurement: unset fields are ``None``, never a spent zero (#1530 §8)."""
    observation = UsageObservation()
    assert observation.input_tokens is None
    assert observation.output_tokens is None
    assert observation.cache_read_tokens is None
    assert observation.cache_write_tokens is None
    assert observation.calls == 1
    with pytest.raises(AttributeError):
        observation.input_tokens = 1  # type: ignore[misc]  # frozen: a record, not a tally


def test_the_null_scope_never_swallows_an_exception() -> None:
    """OFF must not change behaviour: every scope's ``__exit__`` returns ``False`` (#1530 §5)."""
    with pytest.raises(KeyError), NULL_SCOPE:
        raise KeyError("business failure")
    with pytest.raises(KeyError), NULL_PROFILER.span("core.handle", component=Component.CORE):
        raise KeyError("business failure")
    with pytest.raises(KeyError), NULL_PROFILER.trace("dispatch.run"):
        raise KeyError("business failure")
    assert isinstance(NULL_SCOPE, ProfileScope)


def test_the_null_profiler_is_the_stateless_off_path() -> None:
    """No clock, no id, no ContextVar, no dict: OFF is one attribute read and a shared scope."""
    assert NULL_PROFILER.enabled is False
    assert NULL_PROFILER.span("core.handle", component=Component.CORE) is NULL_SCOPE
    assert NULL_PROFILER.attach(None) is NULL_SCOPE
    assert NULL_PROFILER.adopt(None) is NULL_SCOPE
    assert NULL_PROFILER.capture() is None
    assert NULL_PROFILER.enqueue() is None
    NULL_PROFILER.observe_usage(UsageObservation())  # records nothing, returns nothing
    root = NULL_PROFILER.trace("dispatch.run")
    assert isinstance(root, TraceScope)
    assert root.link is None


def test_the_default_capability_promises_nothing() -> None:
    """An app with no profiler must not claim a usage source it never observes (#1530 §8.2)."""
    assert NO_PROFILING.profiler is NULL_PROFILER
    assert NO_PROFILING.usage_source is UsageSource.ADAPTER_AGGREGATE
    assert NO_PROFILING.usage_mode is UsageMode.LIVE
    assert NO_PROFILING.enabled is False


def test_the_wiring_reports_the_sinks_own_switch() -> None:
    """``enabled`` is asked of the injected sink, so a call site has one cheap check, not two."""
    on = RecordingProfiler(on=True)
    off = RecordingProfiler(on=False)
    assert ProfilingWiring(profiler=on).enabled is True
    assert ProfilingWiring(profiler=off).enabled is False
    assert ProfilingWiring().enabled is False
