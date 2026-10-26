"""Every route the page calls is a route this server serves.

`src/ppma/api/gui_assets/js/client.js` is the GUI's only door to PPMA: every screen goes through
it, and it names its routes in one place. A route renamed on the server side does not fail loudly
there - `call` turns 404 and 405 into `Missing`, the areas fall back to their in-memory preview, and
the page keeps rendering with a "not checked yet" label. That is the right behaviour for a backend
that has not landed yet (§ the file's own header), and exactly the wrong behaviour for a rename: the
owner sees preview data on a server that is running, and nothing anywhere fails.

So this test reads the call sites out of the client and asks the composed app whether it serves
them. It is deliberately broader than the field-level tests beside it: those follow one card's keys,
while this follows every call the page makes, across every area it has.

Both directions of a rename are caught, and so is a method change, which is the quieter one - a GET
turned into a POST answers 405, which the client also reads as "this PPMA does not serve X yet".

The route table is read by walking FastAPI's routers (0.143 nests included routers rather than
copying their routes onto the app), so the walk asserts a floor: if a future FastAPI stops
exposing them the way it does today, this fails loudly instead of passing with nothing compared.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import build
from tests.hyper_agent.test_engine_runtime import MemorySecrets

CLIENT = Path(__file__).resolve().parents[2] / "src/ppma/api/gui_assets/js/client.js"

# What exists today (73 distinct routes, 92 served routes), kept below the measured numbers. Both
# are floors, so a parse that silently stops seeing call sites, or a walk that stops finding
# routers, fails rather than comparing an empty set against an empty set.
_CALL_FLOOR = 70
_ROUTE_FLOOR = 85

_METHODS = {"GET", "PUT", "POST", "DELETE", "PATCH"}
_TEXT = re.compile(r"`([^`]*)`|\"([^\"]*)\"")
_CONST = re.compile(r"const (\w+) = (`[^`]*`|\"[^\"]*\")")
_CALL = re.compile(r"(?<![\w.])call\(")


def _source() -> str:
    """The client's source with its comments removed, so prose is not read as a call."""
    text = CLIENT.read_text(encoding="utf-8")
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def _arguments(source: str, opened: int) -> list[str]:
    """The top-level arguments of the call whose `(` sits at ``opened``."""
    depth, index = 0, opened
    while index < len(source):
        if source[index] == "(":
            depth += 1
        elif source[index] == ")":
            depth -= 1
            if depth == 0:
                break
        index += 1
    args: list[str] = []
    current, depth = "", 0
    for char in source[opened + 1 : index]:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        if char == "," and depth == 0:
            args.append(current.strip())
            current = ""
        else:
            current += char
    args.append(current.strip())
    return args


def _paths(source: str) -> set[tuple[str, str]]:
    """Every (method, path) the client calls, with its path constants resolved.

    The paths are built from template strings over a handful of constants, so both the literals and
    those constants are read: a call written as ``call("GET", flowPath)`` names the same route as
    the literal would. A ``${...}`` that is not one of them becomes ``{}``, a wildcard for the
    server's own ``{param}`` to accept.
    """
    consts = dict(_CONST.findall(source))

    def expand(text: str, depth: int = 0) -> str:
        if depth > 6:
            return text

        def substitute(match: re.Match[str]) -> str:
            value = consts.get(match.group(1))
            if value and value.startswith("`"):
                return expand(value[1:-1], depth + 1)
            return "{}"

        text = re.sub(r"\$\{(\w+)\}", substitute, text)
        return re.sub(r"\$\{[^}]*\}", "{}", text)

    def literals(argument: str, seen: frozenset[str] = frozenset()) -> list[str]:
        if argument in consts and argument not in seen:
            return literals(consts[argument], seen | {argument})
        found = [expand(literal[0] or literal[1]) for literal in _TEXT.findall(argument)]
        return [path for path in found if path.startswith("/")]

    calls: set[tuple[str, str]] = set()
    for match in _CALL.finditer(source):
        args = _arguments(source, match.end() - 1)
        if len(args) < 2:
            continue
        method = args[0].strip('"')
        if method not in _METHODS:
            continue
        for path in literals(args[1]):
            calls.add((method, path))
    assert len(calls) >= _CALL_FLOOR, (
        f"the client's calls no longer parse: {len(calls)} distinct routes found, "
        f"{_CALL_FLOOR} expected. Fix the parse before trusting this test."
    )
    return calls


def _routes(
    node: Any, found: list[tuple[str, str]] | None = None, depth: int = 0
) -> list[tuple[str, str]]:
    """Every (method, path) the app serves, walking included routers as well as the app itself."""
    found = [] if found is None else found
    if depth > 8:
        return found
    for route in getattr(node, "routes", []):
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", None)
        if path is not None and methods:
            found.extend((method, path) for method in methods if method in _METHODS)
        inner = getattr(route, "original_router", None)
        if inner is not None and inner is not node:
            _routes(inner, found, depth + 1)
        elif path is None:
            _routes(route, found, depth + 1)
    return found


def _segments(path: str) -> list[str]:
    """A path as segments, with its query string dropped and every placeholder made a `{}`."""
    path = path.split("?")[0]
    return [segment for segment in re.sub(r"\$\{[^}]*\}", "{}", path).split("/") if segment]


def _serves(route: list[str], wanted: list[str]) -> bool:
    """Whether one served route answers the wanted path: a server `{param}` matches anything."""
    if len(route) != len(wanted):
        return False
    for server, client in zip(route, wanted, strict=True):
        if server.startswith("{") and server.endswith("}"):
            continue
        if client == "{}" or server != client:
            return False
    return True


@pytest.fixture(scope="module")
def served(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[list[str]]]:
    """A composed app's routes, by method, each split into segments.

    ``agent="configured"`` is not incidental. `bootstrap` builds the engine manager only for a
    configured agent and `api/app.py` mounts that router only when the manager exists, so a
    fake-profile app would 404 most of the page's calls for a reason that is not a defect - the
    same reason the routing-card payload test builds its app this way.
    """
    root = tmp_path_factory.mktemp("routes")
    app = build(
        "default",
        agent="configured",
        data_dir=root / "data",
        engine_secrets=MemorySecrets(),
        engine_settings_path=root / "engine-settings.json",
    )
    by_method: dict[str, list[list[str]]] = {}
    for method, path in _routes(app):
        by_method.setdefault(method, []).append(_segments(path))
    total = sum(len(routes) for routes in by_method.values())
    assert total >= _ROUTE_FLOOR, (
        f"the app's routes no longer walk: {total} found, {_ROUTE_FLOOR} expected. "
        "Fix the walk before trusting this test."
    )
    assert any(
        route and route[0] == "_local" for routes in by_method.values() for route in routes
    ), "the walk found no local routes, so it is not reading the routers it means to read"
    return by_method


def test_every_route_the_page_calls_is_one_this_server_serves(
    served: dict[str, list[list[str]]],
) -> None:
    """§16: the page asks this server for routes, and every one of them exists here.

    The failure this test exists for is silent on the surface it protects: a renamed route makes
    the client report "this PPMA does not serve X yet", the area drops to preview, and the owner
    reads stand-in data from a server that is answering. Nothing else in this repository would
    notice, because the client's own tests use stand-in responses and the server's own tests name
    their routes directly.

    A method change is reported with the methods that do serve the path, because "this route does
    not exist" and "this route is a GET and the page sends a PUT" are the same silence to the owner
    and different defects to fix.
    """
    unserved: list[str] = []
    for method, path in sorted(_paths(_source())):
        wanted = _segments(path)
        if any(_serves(route, wanted) for route in served.get(method, [])):
            continue
        elsewhere = sorted(
            other
            for other, routes in served.items()
            if other != method and any(_serves(route, wanted) for route in routes)
        )
        shown = "/" + "/".join(wanted)
        also = f" (served for {'/'.join(elsewhere)} instead)" if elsewhere else ""
        unserved.append(f"{method} {shown}{also}")
    assert not unserved, (
        "the page calls routes this server does not serve, so those areas fall back to preview "
        f"and the owner sees stand-in data: {unserved}"
    )
