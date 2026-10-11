"""Generic field constraints for sandbox proposals; missing scoped fields fail closed."""

from typing import Any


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


def check_scope(proposal: dict[str, Any], scope: dict[str, Any]) -> list[str]:
    """Enforce exact values and allow-lists from the accepted dispatch envelope."""
    reasons = []
    commands = proposal.get("commands")
    if not isinstance(commands, list) or not commands:
        return ["a scoped proposal must contain commands"]
    if len(commands) > scope.get("max_commands", 0):
        reasons.append("proposal exceeds authorized effect count")
    for rule in scope.get("rules", []):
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
