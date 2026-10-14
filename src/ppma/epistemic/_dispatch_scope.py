"""Generic field constraints for sandbox proposals; missing scoped fields fail closed.

Two rule shapes are supported. A plain rule names one ``path`` and constrains every value it
resolves to with ``equals`` / ``one_of`` / ``contains``. A *correlated* rule (``by`` + ``text`` +
``contains``) selects a list of items at ``path``, reads each item's own key from ``by``, and
requires that item's text at ``text`` to contain the tokens the ``contains`` mapping lists for that
key — so one recipient cannot borrow another's authorized value.
"""

from typing import Any


def _valid_path(path: Any) -> bool:
    """A non-empty dotted path whose every segment is non-empty (``*`` allowed)."""
    return isinstance(path, str) and bool(path) and all(part for part in path.split("."))


def _rule_problems(rule: Any) -> list[str]:
    """Why one rule does not match the accepted rule shapes (empty list when it does)."""
    if not isinstance(rule, dict):
        return ["each scope rule must be an object"]
    problems: list[str] = []
    if not _valid_path(rule.get("path")):
        problems.append("scope rule needs a dotted 'path'")
    if "by" in rule or "text" in rule:
        if not _valid_path(rule.get("by")):
            problems.append("correlated scope rule needs a dotted 'by'")
        if not _valid_path(rule.get("text")):
            problems.append("correlated scope rule needs a dotted 'text'")
        contains = rule.get("contains")
        if not isinstance(contains, dict) or not all(
            isinstance(key, str)
            and isinstance(tokens, list)
            and all(isinstance(token, str) for token in tokens)
            for key, tokens in contains.items()
        ):
            problems.append("correlated scope rule needs 'contains' as {key: [tokens]}")
        return problems
    if not any(key in rule for key in ("equals", "one_of", "contains")):
        problems.append("scope rule needs 'equals', 'one_of' or 'contains'")
    if "one_of" in rule and not isinstance(rule["one_of"], list):
        problems.append("scope rule 'one_of' must be a list")
    if "contains" in rule and (
        not isinstance(rule["contains"], list)
        or not all(isinstance(token, str) for token in rule["contains"])
    ):
        problems.append("scope rule 'contains' must be a list of tokens")
    return problems


def scope_problems(scope: Any) -> list[str]:
    """Why a proposed ``authorized_scope`` is malformed (empty list when it is valid)."""
    if not isinstance(scope, dict):
        return ["scope must be an object"]
    problems: list[str] = []
    max_commands = scope.get("max_commands")
    if not isinstance(max_commands, int) or isinstance(max_commands, bool) or max_commands < 1:
        problems.append("max_commands must be an integer >= 1")
    unique_paths = scope.get("unique_paths")
    if unique_paths is not None and (
        not isinstance(unique_paths, list) or not all(_valid_path(path) for path in unique_paths)
    ):
        problems.append("unique_paths must be a list of dotted paths")
    rules = scope.get("rules")
    if rules is not None:
        if not isinstance(rules, list):
            problems.append("rules must be a list")
        else:
            for rule in rules:
                problems.extend(_rule_problems(rule))
    return problems


def values_at(value: Any, path: str) -> list[Any]:
    """Read a dotted path, expanding a wildcard over an explicit list."""
    values = [value]
    for part in path.split("."):
        selected = []
        for current in values:
            if part == "*" and isinstance(current, list):
                selected.extend(current)
            elif isinstance(current, dict) and part in current:
                selected.append(current[part])
            else:
                raise ValueError(f"proposal is missing scoped field {path!r}")
        values = selected
    return values


def _check_correlated(proposal: dict[str, Any], rule: dict[str, Any], reasons: list[str]) -> None:
    """Pair each item's key from ``by`` with the tokens ``contains`` authorizes for that key."""
    contains = rule["contains"]
    try:
        items = values_at(proposal, rule["path"])
    except ValueError as exc:
        reasons.append(str(exc))
        return
    for item in items:
        try:
            keys = values_at(item, rule["by"])
        except ValueError as exc:
            reasons.append(str(exc))
            return
        for key in keys:
            tokens = contains.get(key) if isinstance(key, str) else None
            if tokens is None:
                reasons.append(f"proposal targets an unauthorized match at {rule['by']}")
                continue
            try:
                texts = values_at(item, rule["text"])
            except ValueError as exc:
                reasons.append(str(exc))
                return
            if any(
                not isinstance(value, str) or any(token not in value for token in tokens)
                for value in texts
            ):
                reasons.append(f"proposal omits authorized text at {rule['text']}")


def check_scope(proposal: dict[str, Any], scope: dict[str, Any]) -> list[str]:
    """Enforce exact values and allow-lists from the accepted dispatch envelope."""
    reasons = []
    commands = proposal.get("commands")
    if not isinstance(commands, list) or not commands:
        return ["a scoped proposal must contain commands"]
    if len(commands) > scope.get("max_commands", 0):
        reasons.append("proposal exceeds authorized effect count")
    for rule in scope.get("rules", []):
        if "by" in rule and "text" in rule:
            _check_correlated(proposal, rule, reasons)
            continue
        try:
            values = values_at(proposal, rule["path"])
        except ValueError as exc:
            reasons.append(str(exc))
            continue
        if "equals" in rule and any(value != rule["equals"] for value in values):
            reasons.append(f"proposal changes authorized value at {rule['path']}")
        if "one_of" in rule and any(value not in rule["one_of"] for value in values):
            reasons.append(f"proposal exceeds allow-list at {rule['path']}")
        if "contains" in rule and any(
            not isinstance(value, str) or any(token not in value for token in rule["contains"])
            for value in values
        ):
            reasons.append(f"proposal omits authorized text at {rule['path']}")
    for path in scope.get("unique_paths", []):
        try:
            values = values_at(proposal, path)
            if len(values) != len(set(values)):
                reasons.append(f"proposal repeats an authorized effect at {path}")
        except (ValueError, TypeError) as exc:
            reasons.append(f"invalid unique field at {path}: {exc}")
    return reasons
