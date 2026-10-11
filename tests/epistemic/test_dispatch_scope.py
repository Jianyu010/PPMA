"""Sandbox proposals cannot enlarge recipients, alter slots, or omit scoped facts."""

from ppma.epistemic._dispatch_scope import check_scope


def test_named_recipients_and_exact_slot_are_required() -> None:
    scope = {
        "max_commands": 2,
        "unique_paths": ["commands.*.args.to"],
        "rules": [
            {"path": "commands.*.args.to", "one_of": ["alex@example.com", "jordan@example.com"]},
            {"path": "commands.*.slot", "equals": {"start": "14:00", "end": "17:00"}},
            {"path": "commands.*.args.body", "contains": ["14:00", "17:00"]},
        ],
    }
    valid = {
        "commands": [
            {
                "args": {"to": "alex@example.com", "body": "Tennis 14:00 to 17:00?"},
                "slot": {"start": "14:00", "end": "17:00"},
            }
        ]
    }
    assert check_scope(valid, scope) == []
    enlarged = {
        "commands": [
            {
                "args": {"to": "stranger@example.com", "body": "Tennis 14:00 to 17:00?"},
                "slot": {"start": "14:00", "end": "17:00"},
            }
        ]
    }
    assert any("allow-list" in reason for reason in check_scope(enlarged, scope))
    changed = {
        "commands": [
            {
                "args": {"to": "alex@example.com", "body": "Tennis 15:00 to 17:00?"},
                "slot": {"start": "15:00", "end": "17:00"},
            }
        ]
    }
    assert any("authorized value" in reason for reason in check_scope(changed, scope))
    missing = {"commands": [{"args": {"to": "alex@example.com"}}]}
    assert check_scope(missing, scope)


def test_missing_unique_field_is_rejected_without_crashing_the_core() -> None:
    scope = {
        "max_commands": 1,
        "unique_paths": ["commands.*.args.to"],
        "rules": [{"path": "commands.*.args.to", "one_of": ["alex@example.com"]}],
    }
    assert check_scope({"commands": [{"args": {}}]}, scope)
    assert check_scope({"commands": [{"args": {"to": {"unexpected": "object"}}}]}, scope)
