"""Engine trust levels and request labels (ADR-0033 decision 6, #159)."""

import pytest

from ppma.hyper_agent.ports import (
    SENSITIVE,
    AskRequest,
    Attachment,
    ContextBlock,
    EngineTrust,
    TextShape,
    TrustLevel,
    request_labels,
)


def _request(
    context: tuple[ContextBlock, ...] = (),
    attachments: tuple[Attachment, ...] = (),
    sensitivity: frozenset[str] | None = None,
) -> AskRequest:
    return AskRequest(
        task="ingest.gate",
        instructions="i",
        question="q",
        shape=TextShape(),
        context=context,
        attachments=attachments,
        sensitivity=sensitivity,
    )


def test_request_stamp_cannot_downgrade_explicitly_sensitive_context() -> None:
    block = ContextBlock("EVENT", "{}", sensitivity=frozenset({"health"}))
    assert request_labels(_request(context=(block,), sensitivity=frozenset())) == {"health"}
    unlabeled = ContextBlock("NOW", "1")
    assert request_labels(_request(context=(unlabeled,), sensitivity=frozenset({"general"}))) == (
        SENSITIVE | {"general"}
    )
    # With no outer stamp, the same constituent is unknown and fails closed.
    assert request_labels(_request(context=(unlabeled,))) == SENSITIVE


def test_unstamped_blocks_and_attachments_count_as_every_sensitive_label() -> None:
    general = ContextBlock("NOW", "1", sensitivity=frozenset({"general"}))
    assert request_labels(_request(context=(general,))) == {"general"}
    unstamped = ContextBlock("EVENT", "{}")
    assert request_labels(_request(context=(general, unstamped))) == SENSITIVE | {"general"}
    photo = Attachment(name="p", mime_type="image/png", data=b"x")
    assert request_labels(_request(context=(general,), attachments=(photo,))) >= SENSITIVE
    assert request_labels(_request()) == SENSITIVE, "an empty unstamped request fails closed"


def test_levels_seed_their_defaults_and_the_owner_overrides() -> None:
    assert EngineTrust.of(TrustLevel.LOCAL).cleared == SENSITIVE
    assert EngineTrust.of(TrustLevel.APPROVED_CLOUD).cleared == {"personal"}
    assert EngineTrust.of(TrustLevel.CLOUD).cleared == frozenset()
    owned = EngineTrust.of(TrustLevel.CLOUD, ["health", "general"])
    assert owned.cleared == {"health"}
    assert owned.missing({"health", "general", "financial"}) == {"financial"}
    with pytest.raises(ValueError, match="unknown sensitivity labels: secret"):
        EngineTrust.of(TrustLevel.CLOUD, ["secret"])


def test_the_trust_generation_is_a_stable_fingerprint_of_the_pin() -> None:
    """#1006: a literal value, so neither hash randomization nor set order can move it; it
    changes exactly when the level or the cleared labels do."""
    local = EngineTrust.of(TrustLevel.LOCAL)
    assert local.generation == 1763445118
    reordered = EngineTrust(level=TrustLevel.LOCAL, cleared=frozenset(sorted(SENSITIVE)[::-1]))
    assert reordered.generation == local.generation
    narrower = EngineTrust.of(TrustLevel.LOCAL, ["health"])
    other_level = EngineTrust(level=TrustLevel.APPROVED_CLOUD, cleared=local.cleared)
    assert len({local.generation, narrower.generation, other_level.generation}) == 3
