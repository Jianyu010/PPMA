"""Sandbox proposals cannot enlarge recipients, alter slots, or omit scoped facts."""

from ppma.core.pipeline.dispatch_scope import check_scope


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


def test_correlated_rule_pairs_each_command_with_its_own_key() -> None:
    scope = {
        "max_commands": 2,
        "unique_paths": ["commands.*.args.to"],
        "rules": [
            {"path": "commands.*.args.to", "one_of": ["alex@example.com", "jordan@example.com"]},
            {
                "path": "commands.*",
                "by": "args.to",
                "text": "args.body",
                "contains": {
                    "alex@example.com": ["14:00"],
                    "jordan@example.com": ["15:30"],
                },
            },
        ],
    }

    def proposal(alex_body: str, jordan_body: str) -> dict[str, object]:
        return {
            "commands": [
                {"args": {"to": "alex@example.com", "body": alex_body}},
                {"args": {"to": "jordan@example.com", "body": jordan_body}},
            ]
        }

    assert check_scope(proposal("Tennis 14:00", "Tennis 15:30"), scope) == []
    swapped = check_scope(proposal("Tennis 15:30", "Tennis 14:00"), scope)
    assert any("omits authorized text" in reason for reason in swapped)
    assert check_scope(proposal("Tennis", "Tennis"), scope)
    stranger = check_scope(
        {"commands": [{"args": {"to": "sam@example.com", "body": "Tennis 14:00"}}]}, scope
    )
    assert any("unauthorized match" in reason for reason in stranger)
