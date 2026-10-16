"""The owner token reader and the strict authenticator (ADR-0030 decisions 1, 2, 7)."""

import stat
from pathlib import Path

import pytest

from ppma.api.auth import (
    OWNER_TOKEN_ENV,
    DevTokenAuth,
    Principal,
    Role,
    StrictAuth,
    owner_token,
)

_OWNER = "owner-secret-0123456789abcdefghijklmnop"


async def _lookup(token: str) -> str | None:
    return {"app-token": "notes"}.get(token)


def test_owner_token_is_created_owner_only_and_stable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(OWNER_TOKEN_ENV, raising=False)
    path = tmp_path / "ppma" / "setup-token"

    first = owner_token(path)

    assert len(first) >= 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert owner_token(path) == first


def test_owner_token_env_overrides_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(OWNER_TOKEN_ENV, _OWNER)
    path = tmp_path / "setup-token"

    assert owner_token(path) == _OWNER
    assert not path.exists()


def test_owner_token_refuses_a_file_others_can_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(OWNER_TOKEN_ENV, raising=False)
    path = tmp_path / "setup-token"
    path.write_text(_OWNER)
    path.chmod(0o644)

    with pytest.raises(RuntimeError):
        owner_token(path)


@pytest.mark.anyio
async def test_strict_auth_knows_the_owner_and_committed_apps() -> None:
    auth = StrictAuth(_OWNER)

    assert await auth.check(_OWNER, _lookup) == Principal(Role.OWNER)
    assert await auth.check("app-token", _lookup) == Principal(Role.APP, app="notes")
    assert await auth.check("guess", _lookup) is None
    assert await auth.check(None, _lookup) is None


def test_strict_auth_refuses_a_short_owner_token() -> None:
    with pytest.raises(ValueError, match="at least"):
        StrictAuth("short")


@pytest.mark.anyio
async def test_dev_auth_is_owner_and_every_app() -> None:
    principal = await DevTokenAuth().check("anything", _lookup)

    assert principal is not None
    assert principal.is_owner
    assert principal.may_act_as("notes")
    assert principal.may_act_as("mail")
    assert principal.source_app is None
    assert await DevTokenAuth().check(None, _lookup) is None


def test_principals_scope() -> None:
    owner, app = Principal(Role.OWNER), Principal(Role.APP, app="notes")

    assert owner.is_owner
    assert not owner.may_act_as("notes")
    assert not app.is_owner
    assert app.may_act_as("notes")
    assert not app.may_act_as("mail")
    assert app.source_app == "notes"
