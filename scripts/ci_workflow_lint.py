"""Fail loudly on a workflow file GitHub would reject at run creation (#1546).

GitHub parses a workflow file before it makes a run. When the file is invalid (arithmetic in
`${{ }}`, an `inputs.*` a trigger does not declare, broken YAML) every push makes a red run with
no job, no log and no check-run, whatever the file's triggers say. Nothing names the cause, so
`make workflow-lint` checks every `.github/workflows/*.yml` offline in the PR that breaks it:

1. YAML parses and the file has `on` and `jobs`;
2. every `${{ }}` (and every bare `if:`) is a valid GitHub expression: literals, contexts,
   `. [ ] ( ) , !`, comparisons, `&& ||` and the documented functions; no arithmetic;
3. every `inputs.X` is declared on each `workflow_dispatch` / `workflow_call` trigger the file has.

Then, when `actionlint` is on PATH (config: `.github/actionlint.yaml`), it runs that too for the
full schema and expression type checks; `--require-actionlint` makes its absence an error.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

# docs.github.com: "Contexts" and "Evaluate expressions"; both are case-insensitive.
CONTEXTS = frozenset(
    [
        "github",
        "env",
        "vars",
        "job",
        "jobs",
        "steps",
        "runner",
        "secrets",
        "strategy",
        "matrix",
        "needs",
        "inputs",
    ]
)
FUNCTIONS = frozenset(
    [
        "contains",
        "startswith",
        "endswith",
        "format",
        "join",
        "tojson",
        "fromjson",
        "hashfiles",
        "case",
        "success",
        "always",
        "cancelled",
        "failure",
    ]
)
LITERALS = frozenset({"true", "false", "null"})
DISPATCH_TRIGGERS = ("workflow_dispatch", "workflow_call")

_TOKEN = re.compile(
    r"""
    (?P<space>\s+)
  | (?P<string>'(?:[^']|'')*')
  | (?P<number>-?(?:0[xX][0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?))
  | (?P<ident>[A-Za-z_][A-Za-z0-9_-]*)
  | (?P<op>==|!=|<=|>=|&&|\|\||[<>!().\[\],*])
    """,
    re.VERBOSE,
)


def _tokens(text: str) -> tuple[list[tuple[str, str]], list[str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if match is None:
            if text[pos] == "'":
                return tokens, ["unterminated string literal"]
            return tokens, [f"unexpected character {text[pos]!r} (no arithmetic in expressions)"]
        kind = match.lastgroup or ""
        if kind != "space":
            tokens.append((kind, match.group()))
        pos = match.end()
    return tokens, []


class _Parser:
    """Recursive descent over GitHub's expression grammar; records the first error."""

    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> str | None:
        return self.tokens[self.pos][1] if self.pos < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        if self.pos >= len(self.tokens):
            raise SyntaxError("unexpected end of expression")
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def expect(self, value: str) -> None:
        if self.peek() != value:
            found = self.peek()
            raise SyntaxError(
                f"expected {value!r}, found " + (repr(found) if found else "end of expression")
            )
        self.pos += 1

    def parse(self) -> None:
        self.binary(0)
        if self.pos < len(self.tokens):
            raise SyntaxError(f"unexpected {self.tokens[self.pos][1]!r}")

    _LEVELS = (("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="))

    def binary(self, level: int) -> None:
        if level == len(self._LEVELS):
            self.unary()
            return
        self.binary(level + 1)
        while self.peek() in self._LEVELS[level]:
            self.pos += 1
            self.binary(level + 1)

    def unary(self) -> None:
        if self.peek() == "!":
            self.pos += 1
            self.unary()
            return
        self.primary()
        while self.peek() in (".", "["):
            if self.take()[1] == ".":
                kind, value = self.take()
                if kind not in ("ident", "number") and value != "*":
                    raise SyntaxError(f"expected a property name after '.', found {value!r}")
            else:
                if self.peek() == "*":
                    self.pos += 1
                else:
                    self.binary(0)
                self.expect("]")

    def primary(self) -> None:
        kind, value = self.take()
        if kind in ("string", "number"):
            return
        if value == "(":
            self.binary(0)
            self.expect(")")
            return
        if kind != "ident":
            raise SyntaxError(f"unexpected {value!r}")
        name = value.lower()
        if self.peek() == "(":
            if name not in FUNCTIONS:
                raise SyntaxError(f"unknown function {value!r}")
            self.pos += 1
            if self.peek() != ")":
                self.binary(0)
                while self.peek() == ",":
                    self.pos += 1
                    self.binary(0)
            self.expect(")")
        elif name not in LITERALS and name not in CONTEXTS:
            raise SyntaxError(f"unknown context {value!r}")


def input_refs(text: str) -> set[str]:
    """Return the names `text` reads as `inputs.X` or `inputs['X']`, from its tokens.

    Tokens, not a regex over the text: a quoted 'inputs.x' is a string, not a reference, and
    the quoted name in `inputs['x']` is the reference (review F3, F4).
    """
    tokens, _ = _tokens(text)
    refs: set[str] = set()
    for index, (kind, value) in enumerate(tokens):
        if kind != "ident" or value.lower() != "inputs":
            continue
        if index and tokens[index - 1][1] == ".":
            continue  # github.event.inputs.x: a property named inputs, not the context
        after = [token[1] for token in tokens[index + 1 : index + 4]]
        if len(after) >= 2 and after[0] == "." and tokens[index + 2][0] == "ident":
            refs.add(after[1])
        elif after[::2] == ["[", "]"] and tokens[index + 2][0] == "string":
            refs.add(after[1][1:-1].replace("''", "'"))
    return refs


def check_expression(text: str) -> list[str]:
    """Return why `text` (the inside of `${{ }}`) is not a valid GitHub expression."""
    tokens, errors = _tokens(text)
    if errors:
        return errors
    if not tokens:
        return ["empty expression"]
    try:
        _Parser(tokens).parse()
    except SyntaxError as exc:
        return [str(exc.msg)]
    return []


def _embedded(value: str) -> Iterator[tuple[str | None, str]]:
    """Yield (expression, error) for every `${{ … }}` in a string, aware of quoted `}}`."""
    start = value.find("${{")
    while start != -1:
        pos, in_string = start + 3, False
        while pos < len(value):
            if value[pos] == "'":
                in_string = not in_string
            elif not in_string and value.startswith("}}", pos):
                break
            pos += 1
        if pos >= len(value):
            yield None, "unclosed '${{'"
            return
        yield value[start + 3 : pos], ""
        start = value.find("${{", pos + 2)


def _walk(node: Any, path: str) -> Iterator[tuple[str, str, bool]]:
    """Yield (path, string, is_condition) for every string scalar under `node`."""
    if isinstance(node, dict):
        for key, child in node.items():
            child_path = f"{path}.{key}" if path else str(key)
            if key == "if" and isinstance(child, str | bool | int | float):
                yield (
                    child_path,
                    str(child).lower() if isinstance(child, bool) else str(child),
                    True,
                )
            else:
                yield from _walk(child, child_path)
    elif isinstance(node, list):
        for index, child in enumerate(node):
            yield from _walk(child, f"{path}[{index}]")
    elif isinstance(node, str):
        yield path, node, False


def _triggers(parsed: dict[Any, Any]) -> Any:
    # PyYAML reads the bare key `on` as the boolean True (YAML 1.1).
    return parsed.get("on", parsed.get(True))


def check_workflow(path: Path) -> list[str]:
    """Return every problem GitHub would reject `path` for, as `file: where: why` lines."""
    name = path.name
    try:
        parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        return [f"{name}: invalid YAML: {exc}".replace("\n", " ")]
    if not isinstance(parsed, dict):
        return [f"{name}: not a mapping"]
    triggers = _triggers(parsed)
    errors: list[str] = []
    if triggers is None:
        errors.append(f"{name}: no 'on' triggers")
    if not isinstance(parsed.get("jobs"), dict) or not parsed["jobs"]:
        errors.append(f"{name}: no 'jobs'")

    expressions: list[str] = []
    body = {key: value for key, value in parsed.items() if key not in ("on", True)}
    for where, value, is_condition in _walk(body, ""):
        found = list(_embedded(value))
        if is_condition and not found and value.strip():
            found = [(value, "")]
        for expression, error in found:
            if expression is None:
                errors.append(f"{name}: {where}: {error}")
                continue
            expressions.append(expression)
            errors.extend(f"{name}: {where}: {why}" for why in check_expression(expression))

    # `on: workflow_dispatch` and `on: [push, workflow_dispatch]` declare a trigger with no inputs.
    if isinstance(triggers, str):
        triggers = {triggers: None}
    elif isinstance(triggers, list):
        triggers = {str(trigger): None for trigger in triggers}
    if isinstance(triggers, dict):
        used = {ref for text in expressions for ref in input_refs(text)}
        for trigger in DISPATCH_TRIGGERS:
            if trigger not in triggers:
                continue
            spec = triggers[trigger] if isinstance(triggers[trigger], dict) else {}
            inputs = spec.get("inputs")
            if inputs is not None and not isinstance(inputs, dict):
                errors.append(f"{name}: on.{trigger}.inputs is not a mapping")
            declared = set(inputs) if isinstance(inputs, dict) else set()
            for missing in sorted(used - declared):
                errors.append(
                    f"{name}: inputs.{missing} is used but not declared on {trigger}; "
                    "GitHub rejects the whole file"
                )
    return errors


def _actionlint(directory: Path, required: bool) -> int:
    binary = shutil.which("actionlint")
    if binary is None:
        if required:
            print("actionlint is required (--require-actionlint) but not on PATH", file=sys.stderr)
            return 1
        print("workflow-lint: actionlint not on PATH; ran the offline checks only")
        return 0
    files = sorted(str(p) for p in directory.glob("*.y*ml"))
    config = ROOT / ".github" / "actionlint.yaml"
    # shellcheck/pyflakes are style for run: scripts, not what GitHub rejects at run creation.
    args = [binary, "-shellcheck=", "-pyflakes=", "-config-file", str(config), *files]
    code = subprocess.run(args, check=False).returncode  # nosec B603
    if code == 0:
        print("workflow-lint: actionlint found nothing")
    return code


def main(argv: list[str] | None = None) -> int:
    """Check every workflow file; exit 1 on the first file GitHub would reject."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dir", type=Path, default=WORKFLOWS)
    parser.add_argument("--no-actionlint", action="store_true")
    parser.add_argument("--require-actionlint", action="store_true")
    args = parser.parse_args(argv)
    paths = sorted(args.dir.glob("*.yml")) + sorted(args.dir.glob("*.yaml"))
    errors = [error for path in paths for error in check_workflow(path)]
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        return 1
    print(f"workflow-lint: {len(paths)} workflow files parse")
    if args.no_actionlint:
        return 0
    return _actionlint(args.dir, args.require_actionlint)


if __name__ == "__main__":
    sys.exit(main())
