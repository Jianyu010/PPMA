from scripts.validate_merge_policy import validate_required_checks


def test_merge_policy_detects_missing_required_checks():
    assert validate_required_checks({"check"}) == [
        "anti-corruption-gate",
        "hygiene",
        "merge-gate",
    ]


def test_merge_policy_accepts_complete_checks():
    assert validate_required_checks(
        {"check", "hygiene", "anti-corruption-gate", "merge-gate"}
    ) == []
