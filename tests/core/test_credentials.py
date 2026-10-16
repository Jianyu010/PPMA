"""App credentials are Core-committed state (ADR-0030 decision 3, 6).

The Core mints, rotates and revokes app tokens through ``core.commit`` and stores only a hash;
the authenticator reads the committed records, so rotation and revocation survive a restart.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.core.commit import Committer
from ppma.core.credentials import ROTATION_GRACE, Credentials, token_hash
from ppma.core.records import SYSTEM_SPACE
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore
from ppma_contracts.manifest import AppManifest


class _Clock:
    def __init__(self) -> None:
        self.at = datetime(2026, 10, 17, 9, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.at


async def _credentials(clock: _Clock) -> tuple[Credentials, InMemoryStateStore]:
    state = InMemoryStateStore(clock=clock)
    committer = Committer(InMemoryEventLedger(clock=clock), state, clock=clock)
    await committer.register_manifest(AppManifest(app="notes", version="1", display_name="Notes"))
    return Credentials(committer, state, clock=clock), state


@pytest.mark.anyio
async def test_minting_needs_a_registered_manifest() -> None:
    credentials, _ = await _credentials(_Clock())
    with pytest.raises(LookupError):
        await credentials.issue("mail", revoke_previous=False)


@pytest.mark.anyio
async def test_a_minted_token_names_its_app_and_only_its_hash_is_stored() -> None:
    credentials, state = await _credentials(_Clock())
    issued = await credentials.issue("notes", revoke_previous=False)

    assert await credentials.app_for(issued.token) == "notes"
    assert await credentials.app_for("not-a-token") is None
    assert await credentials.app_for("") is None
    stored = await state.list(SYSTEM_SPACE, prefix="credentials/")
    assert [record.key for record in stored] == [f"credentials/tokens/{token_hash(issued.token)}"]
    assert issued.token not in repr([record.value for record in stored])


@pytest.mark.anyio
async def test_a_planned_rotation_keeps_the_old_token_for_the_grace_period() -> None:
    clock = _Clock()
    credentials, _ = await _credentials(clock)
    old = await credentials.issue("notes", revoke_previous=False)
    new = await credentials.issue("notes", revoke_previous=False)

    assert new.previous_valid_until == clock.at + ROTATION_GRACE
    assert await credentials.app_for(old.token) == "notes"
    assert await credentials.app_for(new.token) == "notes"
    clock.at += ROTATION_GRACE + timedelta(seconds=1)
    assert await credentials.app_for(old.token) is None
    assert await credentials.app_for(new.token) == "notes"


@pytest.mark.anyio
async def test_revoke_previous_has_no_grace() -> None:
    credentials, _ = await _credentials(_Clock())
    old = await credentials.issue("notes", revoke_previous=False)
    new = await credentials.issue("notes", revoke_previous=True)

    assert await credentials.app_for(old.token) is None
    assert await credentials.app_for(new.token) == "notes"


@pytest.mark.anyio
async def test_revoke_invalidates_every_token_of_the_app_at_once() -> None:
    clock = _Clock()
    credentials, _ = await _credentials(clock)
    first = await credentials.issue("notes", revoke_previous=False)
    second = await credentials.issue("notes", revoke_previous=False)

    revoked = await credentials.revoke("notes")

    assert (revoked.app, revoked.revoked, revoked.revoked_at) == ("notes", 2, clock.at)
    assert await credentials.app_for(first.token) is None
    assert await credentials.app_for(second.token) is None
    assert (await credentials.revoke("notes")).revoked == 0


@pytest.mark.anyio
async def test_rotation_and_revocation_survive_a_restart(tmp_path: Path) -> None:
    clock = _Clock()
    path = tmp_path / "store.sqlite"
    ledger, state = SqliteEventLedger(path, clock=clock), SqliteStateStore(path, clock=clock)
    committer = Committer(ledger, state, clock=clock)
    await committer.register_manifest(AppManifest(app="notes", version="1", display_name="Notes"))
    before = Credentials(committer, state, clock=clock)
    revoked = await before.issue("notes", revoke_previous=False)
    await before.revoke("notes")
    kept = await before.issue("notes", revoke_previous=False)
    await ledger.close()
    await state.close()

    ledger, state = SqliteEventLedger(path, clock=clock), SqliteStateStore(path, clock=clock)
    after = Credentials(Committer(ledger, state, clock=clock), state, clock=clock)
    try:
        assert await after.app_for(revoked.token) is None
        assert await after.app_for(kept.token) == "notes"
    finally:
        await ledger.close()
        await state.close()
