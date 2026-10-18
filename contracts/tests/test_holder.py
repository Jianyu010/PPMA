"""``app.holder``, claim/release tools and ``acts_as`` (ADR-0039)."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from ppma_contracts.manifest import ActsAs, AppManifest, ToolDecl, ToolEffect, ToolHolding
from ppma_contracts.standard import (
    APP_HOLDER,
    STANDARD_TYPES,
    AppHolderPayload,
    Holder,
    HoldStrength,
)

WORK = "code://github/Jianyu010/PPMA/issues/718"


def test_app_holder_is_a_standard_app_event() -> None:
    standard = STANDARD_TYPES[APP_HOLDER]
    assert standard.payload_model is AppHolderPayload


def test_defaults_are_a_hard_open_report() -> None:
    payload = AppHolderPayload(work=WORK, holder=Holder.NONE)
    assert payload.strength == HoldStrength.HARD
    assert (payload.offered, payload.closed) == (False, False)
    assert (payload.who, payload.until, payload.since) == (None, None, None)


def test_a_soft_user_hold_may_lapse() -> None:
    until = datetime(2026, 10, 20, tzinfo=UTC)
    payload = AppHolderPayload(work=WORK, holder="user", strength="soft", until=until)
    assert payload.until == until


@pytest.mark.parametrize(
    "fields",
    [
        {"holder": "user", "who": "Lin"},
        {"holder": "user", "until": "2026-10-20T00:00:00Z"},
        {"holder": "user", "since": "2026-10-20T00:00:00"},
        {"holder": "nobody"},
        {"holder": "none", "work": ""},
    ],
)
def test_invalid_reports_are_rejected(fields: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        AppHolderPayload.model_validate({"work": WORK, **fields})


def test_someone_else_is_named() -> None:
    payload = AppHolderPayload(work=WORK, holder=Holder.OTHER, who="Lin")
    assert payload.who == "Lin"


def _tool(holding: ToolHolding | None, effect: ToolEffect = ToolEffect.UPDATE) -> ToolDecl:
    return ToolDecl(
        name="code.claim_issue",
        description="Claim an issue for PPMA.",
        input_schema={},
        effect=effect,
        reversible=True,
        holding=holding,
    )


def test_a_tool_holds_nothing_by_default() -> None:
    assert _tool(None).holding is None


def test_a_claim_tool_must_change_the_app() -> None:
    assert _tool(ToolHolding.CLAIM).holding == ToolHolding.CLAIM
    with pytest.raises(ValidationError, match="effect must not be 'none'"):
        _tool(ToolHolding.RELEASE, effect=ToolEffect.NONE)


def test_acts_as_defaults_to_the_user() -> None:
    manifest = AppManifest(app="code", version="1", display_name="Code")
    assert manifest.acts_as == ActsAs.USER
    own = AppManifest(app="code", version="1", display_name="Code", acts_as="own_account")
    assert own.acts_as == ActsAs.OWN_ACCOUNT
