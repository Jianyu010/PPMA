from ppma.runtime.contract_handshake import HandshakeRequest, negotiate


def test_contract_handshake_accepts_matching_capabilities() -> None:
    result = negotiate(
        HandshakeRequest(
            app="health",
            provided_capabilities={"health.read"},
            required_capabilities={"health.read"},
        )
    )
    assert result.accepted


def test_contract_handshake_rejects_missing_capability() -> None:
    result = negotiate(
        HandshakeRequest(
            app="health",
            provided_capabilities=set(),
            required_capabilities={"health.read"},
        )
    )
    assert not result.accepted
    assert "missing capability" in (result.reason or "")
