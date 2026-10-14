from ppma.runtime.admission import validate_capabilities


def test_accepts_available_capabilities() -> None:
    result = validate_capabilities({"health.read": "1.0"}, ["health.read"])
    assert result.accepted


def test_rejects_missing_capabilities() -> None:
    result = validate_capabilities({}, ["health.read"])
    assert not result.accepted
    assert "missing capability" in (result.reason or "")
