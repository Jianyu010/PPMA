"""Issue #1464: saved named API connections; acceptance matrix P01-P18, offline.

Every credential here is a fake memory store; nothing touches the owner's keychain and no
test makes a model or network call.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from ppma.api.app import create_app
from ppma.bootstrap.engine_profiles import (
    CredentialJournal,
    JournalEntry,
    pack_credential,
)
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.ports.engine_profiles import (
    ActiveProfileView,
    NoCredential,
    ProfileActivation,
    ProfileConflict,
    ProfileCreate,
    ProfileCredential,
    ProfileRename,
    ProfileUnavailable,
    ProfileUpdate,
    ProvidedCredential,
    SlotCredential,
)
from ppma.hyper_agent.ports.settings import (
    DispatchCheckIn,
    EngineUpdate,
    PurposeRouteUpdate,
    SettingsConflict,
    TrustUpdate,
)


class MemorySecrets:
    """Offline stand-in for the OS keychain: account -> value, exactly as the real one."""

    def __init__(self, data: dict[str, str] | None = None, *, failing: bool = False) -> None:
        self.data: dict[str, str] = dict(data or {})
        self.failing = failing
        self.writes: list[str] = []

    def get(self, account: str) -> str | None:
        if self.failing:
            raise RuntimeError("keychain is locked")
        return self.data.get(account)

    def set(self, account: str, secret: str) -> None:
        if self.failing:
            raise RuntimeError("keychain refused the credential")
        self.writes.append(account)
        self.data[account] = secret

    def delete(self, account: str) -> None:
        if self.failing:
            raise RuntimeError("keychain could not remove the credential")
        self.data.pop(account, None)


class Recorder:
    """Stands in for ``_build`` so a test can see exactly what a slot would send."""

    def __init__(self) -> None:
        self.calls: list[tuple[dict[str, Any], str | None]] = []

    def __call__(self, value: dict[str, Any], secret: str | None) -> Any:
        self.calls.append((dict(value), secret))
        return None


def manager(
    tmp_path: Path, secrets: MemorySecrets | None = None, recorder: Recorder | None = None
) -> EngineManager:
    built = recorder or Recorder()
    instance = EngineManager(path=tmp_path / "engines.json", secrets=secrets or MemorySecrets())
    instance._build = built  # type: ignore[method-assign]
    return instance


def provided(key: str) -> ProvidedCredential:
    return ProvidedCredential(kind="provided", api_key=key)


def create(
    name: str,
    *,
    base_url: str = "https://one.test/v1",
    model: str = "model-a",
    credential: Any = None,
    tier: int | None = None,
) -> ProfileCreate:
    return ProfileCreate(
        name=name,
        base_url=base_url,
        model=model,
        credential=credential if credential is not None else provided("key-1"),
        tier=tier,
    )


def stored(secrets: MemorySecrets, account: str) -> str | None:
    raw = secrets.data.get(account)
    return None if raw is None else json.loads(raw)["key"]


# -- P01 / P03 --------------------------------------------------------------------------


def test_p01_two_saved_connections_are_independent_and_saving_never_activates(
    tmp_path: Path,
) -> None:
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    first = instance.create_profile(create("Work", model="model-a"))
    second = instance.create_profile(
        create(
            "Personal",
            base_url="https://two.test/v1",
            model="model-b",
            credential=provided("key-2"),
        )
    )
    listed = instance.profiles()
    assert [item.name for item in listed.items] == ["Work", "Personal"]
    assert all(item.credential_state == "present" for item in listed.items)
    # Saving is never "use": the slot still has nothing configured.
    assert instance.views()[0].kind is None
    assert listed.active["main"] is None
    assert first.id != second.id
    # P03: two keys for the same URL never overwrite each other.
    third = instance.create_profile(create("Same URL other key", credential=provided("key-3")))
    assert stored(secrets, _ref(instance, first.id) or "") == "key-1"
    assert stored(secrets, _ref(instance, third.id) or "") == "key-3"
    assert _ref(instance, first.id) != _ref(instance, third.id)


def _ref(instance: EngineManager, profile_id: str) -> str | None:
    return instance._book.items[profile_id].credential_ref


# -- P02 --------------------------------------------------------------------------------


def test_p02_switching_back_and_forth_and_after_restart_uses_the_right_credential(
    tmp_path: Path,
) -> None:
    secrets = MemorySecrets()
    recorder = Recorder()
    instance = manager(tmp_path, secrets, recorder)
    first = instance.create_profile(create("A", model="model-a"))
    second = instance.create_profile(
        create("B", base_url="https://two.test/v1", model="model-b", credential=provided("key-2"))
    )
    view = instance.activate_profile(
        "main",
        ProfileActivation(
            profile_id=first.id, expected_profile_revision=1, expected_slot_revision=0
        ),
    )
    assert (view.base_url, view.model, view.has_api_key) == ("https://one.test/v1", "model-a", True)
    assert (view.profile_id, view.profile_name, view.profile_revision) == (first.id, "A", 1)
    assert recorder.calls[-1][0]["base_url"] == "https://one.test/v1"
    assert recorder.calls[-1][1] == "key-1"
    view = instance.activate_profile(
        "main",
        ProfileActivation(
            profile_id=second.id,
            expected_profile_revision=1,
            expected_slot_revision=view.settings_revision,
        ),
    )
    assert (view.base_url, view.model) == ("https://two.test/v1", "model-b")
    assert recorder.calls[-1][1] == "key-2"
    # Restart: the same vault, a new manager, and switching still sends the saved keys.
    restarted = manager(tmp_path, secrets, recorder)
    listed = restarted.profiles()
    assert [item.name for item in listed.items] == ["A", "B"]
    assert listed.active["main"] == ActiveProfileView(
        slot="main", id=second.id, name="B", revision=1, outdated=False
    )
    view = restarted.activate_profile(
        "main",
        ProfileActivation(
            profile_id=first.id, expected_profile_revision=1, expected_slot_revision=2
        ),
    )
    assert recorder.calls[-1][0]["model"] == "model-a"
    assert recorder.calls[-1][1] == "key-1"
    assert view.has_api_key is True


# -- P04 --------------------------------------------------------------------------------


def test_p04_a_copy_requires_the_exact_same_url_and_never_reuses_a_key_across_urls(
    tmp_path: Path,
) -> None:
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    saved = instance.create_profile(create("A", model="model-a"))
    # Same URL, copied from the saved connection: allowed.
    copy = instance.create_profile(
        create(
            "A copy",
            credential=ProfileCredential(
                kind="profile", profile_id=saved.id, expected_profile_revision=1
            ),
        )
    )
    assert copy.id != saved.id
    assert _ref(instance, copy.id) != _ref(instance, saved.id)
    # Another URL with a copied key: refused, and nothing was written.
    with pytest.raises(ValueError, match="different URL"):
        instance.create_profile(
            create(
                "A moved",
                base_url="https://elsewhere.test/v1",
                credential=ProfileCredential(
                    kind="profile", profile_id=saved.id, expected_profile_revision=1
                ),
            )
        )
    assert len(instance.profiles().items) == 2
    # An endpoint without a key is saved explicitly, never as an empty string.
    vault = instance.create_profile(
        create("No key", base_url="https://local.test/v1", credential=NoCredential(kind="none"))
    )
    assert vault.credential_state == "absent"
    assert _ref(instance, vault.id) is None


def test_p04_saving_the_running_slot_copies_its_exact_binding(tmp_path: Path) -> None:
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    view = instance.update(
        "main",
        EngineUpdate(
            kind="openai", base_url="https://one.test/v1", model="model-a", api_key="key-1"
        ),
    )
    saved = instance.create_profile(
        create(
            "Current",
            credential=SlotCredential(
                kind="slot", slot="main", expected_slot_revision=view.settings_revision
            ),
        )
    )
    assert saved.credential_state == "present"
    # A stale slot revision is a conflict, not a silent copy of a newer key.
    with pytest.raises(ProfileConflict):
        instance.create_profile(
            create(
                "Stale",
                credential=SlotCredential(
                    kind="slot", slot="main", expected_slot_revision=view.settings_revision - 1
                ),
            )
        )


# -- P05 --------------------------------------------------------------------------------


def test_p05_a_failed_keychain_write_leaves_the_old_connection_and_says_so(tmp_path: Path) -> None:
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    saved = instance.create_profile(create("A", model="model-a"))
    before = instance.profiles()
    secrets.failing = True
    with pytest.raises(ProfileUnavailable):
        instance.update_profile(
            saved.id,
            ProfileUpdate(
                base_url="https://one.test/v1",
                model="model-a2",
                credential=provided("key-2"),
                expected_revision=1,
            ),
        )
    after = instance.profiles()
    assert after.items == before.items
    assert _ref(instance, saved.id) is not None
    # The reference this save failed to publish stays in the journal, named and unknown to
    # the file, so the next start erases exactly it and nothing else (#1464 §8.1).
    journal = CredentialJournal(CredentialJournal.path_for(tmp_path / "engines.json"))
    pending = [entry.ref for entry in journal.entries()]
    assert len(pending) == 1
    assert pending[0].startswith(f"profile:{saved.id}:credential:")
    assert after.items[0].credential_state == "present"
    # While the vault is still locked the journal keeps the reference: recovery is retried.
    assert EngineManager(path=tmp_path / "engines.json", secrets=secrets).profiles().items
    # A start with a working vault finishes that cleanup and leaves the saved one alone.
    secrets.failing = False
    restarted = EngineManager(path=tmp_path / "engines.json", secrets=secrets)
    assert pending[0] not in secrets.data
    assert not journal.path.exists()
    assert restarted.profiles().items[0].credential_state == "present"


def test_p05_a_failed_settings_publish_rolls_the_keychain_back(tmp_path: Path) -> None:
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    saved = instance.create_profile(create("A", model="model-a"))

    def failing(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    instance._persist = failing  # type: ignore[method-assign]
    with pytest.raises(ProfileUnavailable, match="Unable to save"):
        instance.update_profile(
            saved.id,
            ProfileUpdate(
                base_url="https://one.test/v1",
                model="model-a2",
                credential=provided("key-2"),
                expected_revision=1,
            ),
        )
    # The saved connection is unchanged and the new key was not left behind.
    assert _ref(instance, saved.id) is not None
    assert len(secrets.data) == 1
    assert instance.profiles().items[0].model == "model-a"


# -- P06 --------------------------------------------------------------------------------


def test_p06_the_same_idempotency_key_creates_one_connection_and_activates_once(
    tmp_path: Path,
) -> None:
    instance = manager(tmp_path, MemorySecrets())
    first = instance.create_profile(create("A"), idempotency_key="abc")
    again = instance.create_profile(create("A"), idempotency_key="abc")
    assert first.id == again.id
    assert len(instance.profiles().items) == 1
    with pytest.raises(ProfileConflict):
        instance.create_profile(create("Other"), idempotency_key="abc")
    activation = ProfileActivation(
        profile_id=first.id, expected_profile_revision=1, expected_slot_revision=0
    )
    view = instance.activate_profile("main", activation, idempotency_key="switch")
    replay = instance.activate_profile("main", activation, idempotency_key="switch")
    assert replay.settings_revision == view.settings_revision
    assert instance.profiles().items[0].used_by == ["main"]


# -- P07 --------------------------------------------------------------------------------


def test_p07_a_stale_revision_is_a_conflict_not_a_silent_overwrite(tmp_path: Path) -> None:
    instance = manager(tmp_path, MemorySecrets())
    saved = instance.create_profile(create("A"))
    view = instance.update(
        "main",
        EngineUpdate(kind="openai", base_url="https://one.test/v1", model="model-a"),
    )
    with pytest.raises(SettingsConflict):
        instance.update(
            "main",
            EngineUpdate(
                kind="openai",
                base_url="https://two.test/v1",
                model="model-b",
                expected_revision=view.settings_revision - 1,
            ),
        )
    with pytest.raises(ProfileConflict):
        instance.update_profile(
            saved.id,
            ProfileUpdate(
                base_url="https://one.test/v1",
                model="model-z",
                credential=provided("key-9"),
                expected_revision=0,
            ),
        )


# -- P08 / P09 / P10 --------------------------------------------------------------------


def test_p08_deleting_an_unused_connection_removes_its_own_credential_only(tmp_path: Path) -> None:
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    first = instance.create_profile(create("A"))
    second = instance.create_profile(create("B", credential=provided("key-2")))
    gone = _ref(instance, second.id)
    instance.activate_profile(
        "main",
        ProfileActivation(
            profile_id=first.id, expected_profile_revision=1, expected_slot_revision=0
        ),
    )
    outcome = instance.delete_profile(second.id, 1)
    assert outcome.status == "deleted"
    assert [item.name for item in instance.profiles().items] == ["A"]
    assert gone is not None
    assert gone not in secrets.data
    assert stored(secrets, _ref(instance, first.id) or "") == "key-1"
    assert instance.views()[0].profile_name == "A"


def test_p09_deleting_a_running_connection_is_refused_and_names_its_slots(tmp_path: Path) -> None:
    instance = manager(tmp_path, MemorySecrets())
    saved = instance.create_profile(create("A"))
    instance.activate_profile(
        "main",
        ProfileActivation(
            profile_id=saved.id, expected_profile_revision=1, expected_slot_revision=0
        ),
    )
    with pytest.raises(ProfileConflict) as caught:
        instance.delete_profile(saved.id, 1)
    assert caught.value.slots == ("main",)
    assert len(instance.profiles().items) == 1
    assert instance.views()[0].profile_id == saved.id


def test_p10_an_unavailable_keychain_leaves_the_delete_pending_then_finishing(
    tmp_path: Path,
) -> None:
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    saved = instance.create_profile(create("A"))
    ref = _ref(instance, saved.id)
    instance._credentials._store = MemorySecrets(secrets.data, failing=True)
    outcome = instance.delete_profile(saved.id, 1)
    assert outcome.status == "pending_cleanup"
    # The metadata is gone, the credential is not, and the file says so.
    assert instance.profiles().items == []
    assert instance.profiles().pending_cleanup == [saved.id]
    document = json.loads((tmp_path / "engines.json").read_text())
    assert saved.id in document["connection_profiles"]["deletions"]
    # A restart with a working vault finishes it and records that it did.
    restarted = EngineManager(path=tmp_path / "engines.json", secrets=secrets)
    assert restarted.profiles().pending_cleanup == []
    assert ref is not None
    assert ref not in secrets.data
    assert save_document(tmp_path)["connection_profiles"]["deletions"] == {}


def save_document(tmp_path: Path) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads((tmp_path / "engines.json").read_text()))


# -- P11 --------------------------------------------------------------------------------


def test_p11_updating_a_saved_connection_never_moves_the_running_slot(tmp_path: Path) -> None:
    instance = manager(tmp_path, MemorySecrets())
    saved = instance.create_profile(create("A", model="model-a"))
    running = instance.activate_profile(
        "main",
        ProfileActivation(
            profile_id=saved.id, expected_profile_revision=1, expected_slot_revision=0
        ),
    )
    updated = instance.update_profile(
        saved.id,
        ProfileUpdate(
            base_url="https://one.test/v1",
            model="model-b",
            credential=provided("key-1"),
            expected_revision=1,
        ),
    )
    assert updated.revision == 2
    view = instance.views()[0]
    assert view.model == "model-a"
    assert view.settings_revision == running.settings_revision
    assert view.profile_revision == 1
    assert view.profile_outdated is True
    assert instance.profiles().active["main"] == ActiveProfileView(
        slot="main", id=saved.id, name="A", revision=1, outdated=True
    )


# -- P12 --------------------------------------------------------------------------------


def test_p12_every_save_path_keeps_the_saved_connections(tmp_path: Path) -> None:
    instance = manager(tmp_path, MemorySecrets())
    saved = instance.create_profile(create("A"))
    instance.update(
        "main", EngineUpdate(kind="openai", base_url="https://one.test/v1", model="model-a")
    )
    instance.set_trust("main", TrustUpdate(trust="local"))
    # A dispatch check-in is one more save path. "main" is a candidate on every host because it is
    # an openai slot; a CLI id exists only where that executable is installed, so naming one here
    # would make this test depend on the developer's machine.
    instance.set_dispatch("main", DispatchCheckIn(checked_in=True))
    instance.update("main", EngineUpdate(kind=None, forget=True))
    instance.update(
        "system1", EngineUpdate(kind="openai", base_url="https://s1.test/v1", model="model-s")
    )
    instance.update("system1", EngineUpdate(kind=None))
    document = save_document(tmp_path)
    assert [item["id"] for item in document["connection_profiles"]["items"]] == [saved.id]
    assert instance.profiles().items[0].name == "A"


def test_p12_a_trust_change_keeps_the_source_marker_but_a_settings_change_clears_it(
    tmp_path: Path,
) -> None:
    instance = manager(tmp_path, MemorySecrets())
    saved = instance.create_profile(create("A"))
    instance.activate_profile(
        "main",
        ProfileActivation(
            profile_id=saved.id, expected_profile_revision=1, expected_slot_revision=0
        ),
    )
    assert instance.set_trust("main", TrustUpdate(trust="local")).profile_id == saved.id
    view = instance.update(
        "main", EngineUpdate(kind="openai", base_url="https://two.test/v1", model="model-b")
    )
    assert view.profile_id is None
    assert instance.profiles().items[0].used_by == []


# -- P13 --------------------------------------------------------------------------------


def test_p13_an_old_file_loads_empty_and_a_get_never_writes(tmp_path: Path) -> None:
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {
                    "main": {"kind": "openai", "base_url": "https://one.test/v1", "model": "m"}
                },
                "dispatch": {},
                "remembered": {},
                "pins": {},
            }
        )
    )
    before = path.read_text()
    instance = manager(tmp_path, MemorySecrets())
    assert instance.profiles().items == []
    assert instance.views()[0].settings_revision == 0
    assert path.read_text() == before  # opening the page migrates nothing


def test_p13_a_bad_item_is_isolated_and_reported(tmp_path: Path) -> None:
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": None}, "system1": {"kind": None}},
                "connection_profiles": {
                    "schema_version": 1,
                    "revision": 3,
                    "items": [
                        {"id": "", "name": "broken"},
                        {
                            "id": "01GOOD",
                            "revision": 1,
                            "name": "Good",
                            "kind": "openai",
                            "base_url": "https://one.test/v1",
                            "model": "m",
                            "credential_ref": None,
                            "created_at": "2026-10-27T01:00:00+00:00",
                            "updated_at": "2026-10-27T01:00:00+00:00",
                        },
                    ],
                },
            }
        )
    )
    instance = manager(tmp_path, MemorySecrets())
    listed = instance.profiles()
    assert [item.name for item in listed.items] == ["Good"]
    assert listed.problems


def test_p13_an_unknown_schema_is_read_only_and_written_back_verbatim(tmp_path: Path) -> None:
    future = {"schema_version": 9, "surprise": {"kept": True}}
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": None}, "system1": {"kind": None}},
                "connection_profiles": future,
            }
        )
    )
    instance = manager(tmp_path, MemorySecrets())
    assert instance.profiles().problems
    with pytest.raises(ProfileUnavailable):
        instance.create_profile(create("A"))
    # An ordinary settings save still keeps the region it does not understand.
    instance.update("main", EngineUpdate(kind="openai", base_url="https://one.test/v1", model="m"))
    assert json.loads(path.read_text())["connection_profiles"] == future


# -- P14 --------------------------------------------------------------------------------


def _client(
    tmp_path: Path, secrets: MemorySecrets | None = None
) -> tuple[TestClient, EngineManager]:
    instance = EngineManager(path=tmp_path / "engines.json", secrets=secrets or MemorySecrets())
    app = create_app(
        runtime=_Runtime(),  # type: ignore[arg-type]
        views=_Views(),  # type: ignore[arg-type]
        core=_Core(),  # type: ignore[arg-type]
        auth=_Auth(),  # type: ignore[arg-type]
        engine_settings=instance,
        engine_profiles=instance,
        setup_token=instance.setup_token,
    )
    return TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 12345)), instance


class _Runtime:
    def liveness(self) -> Any:  # pragma: no cover - never reached in these tests
        raise NotImplementedError


class _Views:
    """Enough of the views port: the profile router never touches it."""


class _Core:  # pragma: no cover - never reached in these tests
    pass


class _Auth:  # pragma: no cover - never reached in these tests
    def authorize(self, *args: object, **kwargs: object) -> None:
        raise NotImplementedError


def test_p14_the_profiles_api_refuses_foreign_callers_and_never_caches_or_leaks(
    tmp_path: Path,
) -> None:
    client, instance = _client(tmp_path)
    headers = {"X-PPMA-Setup-Token": instance.setup_token}
    assert client.get("/_local/engine-profiles").status_code == 401
    created = client.post(
        "/_local/engine-profiles",
        json=create("A").model_dump(),
        headers=headers,
    )
    assert created.status_code == 201, created.text
    assert created.headers["cache-control"] == "no-store"
    assert "key-1" not in created.text
    assert created.json()["credential_state"] == "present"
    listed = client.get("/_local/engine-profiles", headers=headers)
    assert listed.status_code == 200
    assert listed.headers["cache-control"] == "no-store"
    assert "key-1" not in listed.text
    assert "credential_ref" not in listed.text
    # A non-JSON POST is refused before any body is read as a connection.
    assert (
        client.post(
            "/_local/engine-profiles",
            content=json.dumps(create("B").model_dump()),
            headers={**headers, "content-type": "text/plain"},
        ).status_code
        == 415
    )
    # A cross-origin browser request is refused.
    assert (
        client.get(
            "/_local/engine-profiles",
            headers={**headers, "origin": "https://evil.test"},
        ).status_code
        == 403
    )


def test_p14_a_validation_error_never_echoes_the_secret(tmp_path: Path) -> None:
    client, instance = _client(tmp_path)
    headers = {"X-PPMA-Setup-Token": instance.setup_token}
    body = create("A").model_dump() | {"unknown": "x"}
    response = client.post("/_local/engine-profiles", json=body, headers=headers)
    assert response.status_code == 422
    assert "key-1" not in response.text


def test_p14_the_api_maps_conflicts_and_missing_items(tmp_path: Path) -> None:
    client, instance = _client(tmp_path)
    headers = {"X-PPMA-Setup-Token": instance.setup_token}
    assert (
        client.delete(
            "/_local/engine-profiles/nope?expected_revision=1", headers=headers
        ).status_code
        == 404
    )
    saved = client.post("/_local/engine-profiles", json=create("A").model_dump(), headers=headers)
    profile_id = saved.json()["id"]
    activated = client.post(
        "/_local/engines/main/activate-profile",
        json={
            "profile_id": profile_id,
            "expected_profile_revision": 1,
            "expected_slot_revision": 0,
        },
        headers=headers,
    )
    assert activated.status_code == 200, activated.text
    assert "key-1" not in activated.text
    conflict = client.delete(
        f"/_local/engine-profiles/{profile_id}?expected_revision=1", headers=headers
    )
    assert conflict.status_code == 409
    assert "main" in conflict.json()["detail"]
    renamed = client.patch(
        f"/_local/engine-profiles/{profile_id}",
        json={"name": "Renamed", "expected_revision": 1},
        headers=headers,
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Renamed"
    assert (
        client.delete(
            f"/_local/engine-profiles/{profile_id}?expected_revision=1", headers=headers
        ).status_code
        == 409
    )  # still in use


# -- P17 --------------------------------------------------------------------------------


def test_p17_no_metadata_file_or_view_carries_a_secret(tmp_path: Path) -> None:
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    saved = instance.create_profile(create("A", credential=provided("super-secret-key")))
    instance.activate_profile(
        "main",
        ProfileActivation(
            profile_id=saved.id, expected_profile_revision=1, expected_slot_revision=0
        ),
    )
    text = (tmp_path / "engines.json").read_text()
    for leaked in ("super-secret-key", "api_key", "Authorization"):
        assert leaked not in text
    listed = instance.profiles().model_dump(mode="json")
    views = [view.model_dump(mode="json") for view in instance.views()]
    assert "super-secret-key" not in json.dumps(listed) + json.dumps(views)


# -- P18 --------------------------------------------------------------------------------


def test_p18_a_crash_after_the_keychain_write_is_cleaned_up_on_the_next_start(
    tmp_path: Path,
) -> None:
    secrets = MemorySecrets()
    journal = CredentialJournal(CredentialJournal.path_for(tmp_path / "engines.json"))
    orphan = "profile:01ORPHAN:credential:01REV"
    secrets.set(orphan, pack_credential("https://one.test/v1", "unpublished"))
    journal.record(
        JournalEntry(ref=orphan, state="writing", base_url="https://one.test/v1", at=_at())
    )
    instance = manager(tmp_path, secrets)
    assert instance.profiles().items == []
    assert orphan not in secrets.data
    assert not journal.path.exists()


def test_p18_a_published_credential_survives_a_crash_before_the_journal_was_settled(
    tmp_path: Path,
) -> None:
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    saved = instance.create_profile(create("A"))
    ref = _ref(instance, saved.id) or ""
    journal = CredentialJournal(CredentialJournal.path_for(tmp_path / "engines.json"))
    journal.record(JournalEntry(ref=ref, state="writing", base_url="https://one.test/v1", at=_at()))
    restarted = manager(tmp_path, secrets)
    assert ref in secrets.data  # published, so the file is the record: never erased
    assert restarted.profiles().items[0].credential_state == "present"
    assert not journal.path.exists()


def test_p18_a_pending_cleanup_entry_is_retried(tmp_path: Path) -> None:
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    saved = instance.create_profile(create("A"))
    ref = _ref(instance, saved.id) or ""
    instance.delete_profile(saved.id, 1)
    assert ref not in secrets.data


def _at() -> str:
    return datetime.now(UTC).isoformat()


# -- Review follow-ups: F1, F3, F4, F5, F7 ----------------------------------------------


def test_f01_a_vault_refusal_is_a_503_on_every_route_never_a_500(tmp_path: Path) -> None:
    """The keychain answers a locked vault with ``RuntimeError``; no route may leak it as a 500."""
    secrets = MemorySecrets()
    client, instance = _client(tmp_path, secrets)
    headers = {"X-PPMA-Setup-Token": instance.setup_token}
    created = client.post("/_local/engine-profiles", json=create("A").model_dump(), headers=headers)
    assert created.status_code == 201, created.text
    profile_id = created.json()["id"]
    secrets.failing = True  # the vault locks after the save
    # In this order, so each call presents the revision the previous one left. Only the rename
    # succeeds, so it is the one call that moves a revision (#1464 F11).
    attempts: dict[str, Any] = {}
    for name, response in [
        ("list", client.get("/_local/engine-profiles", headers=headers)),
        (
            "create",
            client.post(
                "/_local/engine-profiles",
                json=create(
                    "B",
                    credential={
                        "kind": "profile",
                        "profile_id": profile_id,
                        "expected_profile_revision": 1,
                    },
                ).model_dump(),
                headers=headers,
            ),
        ),
        (
            "update",
            client.put(
                f"/_local/engine-profiles/{profile_id}",
                json={
                    "base_url": "https://one.test/v1",
                    "model": "model-a",
                    "credential": {
                        "kind": "profile",
                        "profile_id": profile_id,
                        "expected_profile_revision": 1,
                    },
                    "expected_revision": 1,
                },
                headers=headers,
            ),
        ),
        (
            "activate",
            client.post(
                "/_local/engines/main/activate-profile",
                json={
                    "profile_id": profile_id,
                    "expected_profile_revision": 1,
                    "expected_slot_revision": 0,
                },
                headers=headers,
            ),
        ),
        (
            "rename",
            client.patch(
                f"/_local/engine-profiles/{profile_id}",
                json={"name": "B", "expected_revision": 1},
                headers=headers,
            ),
        ),
        (
            "delete",
            client.delete(
                f"/_local/engine-profiles/{profile_id}?expected_revision=2", headers=headers
            ),
        ),
    ]:
        attempts[name] = response
    for name, response in attempts.items():
        assert response.status_code != 500, f"{name} leaked the vault failure: {response.text}"
        assert "key-1" not in response.text
    # Reading never needs the vault, so the page still lists what it knows.
    assert attempts["list"].status_code == 200
    for name in ("create", "update", "activate"):
        assert attempts[name].status_code == 503, name
        assert "unavailable" in attempts[name].json()["detail"], name
    assert attempts["delete"].status_code == 202, "the metadata is gone; the key waits for a retry"
    secrets.failing = False
    assert client.get("/_local/engines", headers=headers).json()[0]["profile_id"] is None


def test_f03_a_stale_slot_revision_is_a_conflict_not_a_malformed_field(tmp_path: Path) -> None:
    """The GUI sends the revision it read; a newer one means reload, not "fix your request"."""
    client, instance = _client(tmp_path)
    headers = {"X-PPMA-Setup-Token": instance.setup_token}
    body = {"kind": "openai", "base_url": "https://one.test/v1", "model": "model-a"}
    stale = client.put(
        "/_local/engines/main", json=body | {"expected_revision": 99}, headers=headers
    )
    assert stale.status_code == 409, stale.text
    assert "reload" in stale.json()["detail"]
    current = client.get("/_local/engines", headers=headers).json()[0]["settings_revision"]
    accepted = client.put(
        "/_local/engines/main", json=body | {"expected_revision": current}, headers=headers
    )
    assert accepted.status_code == 200, accepted.text


def test_f04_a_newer_saved_connection_region_is_never_erased_by_this_build(
    tmp_path: Path,
) -> None:
    """A journaled reference this build cannot see may be a newer build's live key: keep it."""
    path = tmp_path / "engines.json"
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    saved = instance.create_profile(create("A"))
    ref = _ref(instance, saved.id) or ""
    raw = json.loads(path.read_text())
    # A newer build's region: same item, a schema_version this build refuses to interpret.
    raw["connection_profiles"]["schema_version"] = 2
    path.write_text(json.dumps(raw))
    journal = CredentialJournal(CredentialJournal.path_for(path))
    journal.record(JournalEntry(ref=ref, state="cleanup", base_url="https://one.test/v1", at=_at()))
    restarted = manager(tmp_path, secrets)
    assert ref in secrets.data, "an unreadable region must not turn a live key into garbage"
    assert [entry.ref for entry in journal.entries()] == [ref], "the pending cleanup stays pending"
    assert restarted.profiles().problems


def test_f05_an_unreadable_timestamp_skips_one_item_instead_of_failing_the_read(
    tmp_path: Path,
) -> None:
    """A hand-edited time is one reported problem; the page still lists what it can read."""
    path = tmp_path / "engines.json"
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    instance.create_profile(create("A"))
    raw = json.loads(path.read_text())
    raw["connection_profiles"]["items"][0]["created_at"] = "yesterday-ish"
    path.write_text(json.dumps(raw))
    restarted = manager(tmp_path, secrets)
    listed = restarted.profiles()
    assert listed.items == []
    assert listed.problems, "the skipped item is reported, not silently dropped"
    assert len(restarted.views()) == 2, "reading the slots still works"


def _digest(directory: Path, key: str) -> str:
    """The replay digest one create of a fixed connection persisted for its key."""
    instance = manager(directory, MemorySecrets())
    instance.create_profile(create("A", credential=provided(key)), idempotency_key="same-key")
    raw = json.loads((directory / "engines.json").read_text())
    return str(raw["connection_profiles"]["idempotency"][0]["fingerprint"])


def test_f07_the_replay_digest_never_derives_from_the_key(tmp_path: Path) -> None:
    """The digest is written to disk, so it must describe the request and never the secret."""
    assert _digest(tmp_path / "one", "key-1") == _digest(tmp_path / "two", "key-2")


def test_f07_an_idempotency_key_reused_with_another_key_is_a_conflict(tmp_path: Path) -> None:
    """Two differently-keyed requests still tell apart once the digest ignores the key."""
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    first = instance.create_profile(create("A"), idempotency_key="same-key")
    replayed = instance.create_profile(create("A"), idempotency_key="same-key")
    assert replayed.id == first.id, "the same request replays its own result"
    with pytest.raises(ProfileConflict):
        instance.create_profile(
            create("A", credential=provided("key-2")), idempotency_key="same-key"
        )
    assert stored(secrets, _ref(instance, first.id) or "") == "key-1", "the first key stands"
    text = (tmp_path / "engines.json").read_text()
    for leaked in ("key-1", "key-2"):
        assert leaked not in text


# -- Second review round: F11, F13, F14, F15, F16, F17 ----------------------------------


def test_f11_a_rename_moves_the_revision_so_an_older_window_is_told(tmp_path: Path) -> None:
    """Two windows holding revision 1: the rename wins once, the stale one is a conflict."""
    instance = manager(tmp_path, MemorySecrets())
    saved = instance.create_profile(create("A"))
    renamed = instance.rename_profile(saved.id, ProfileRename(name="B", expected_revision=1))
    assert (renamed.name, renamed.revision) == ("B", 2)
    with pytest.raises(ProfileConflict):
        instance.rename_profile(saved.id, ProfileRename(name="C", expected_revision=1))
    assert instance.profiles().items[0].name == "B"


def test_f11_a_rename_never_reports_the_running_slot_as_outdated(tmp_path: Path) -> None:
    """A new name is not a new endpoint: the slot running it keeps running it, unchanged."""
    instance = manager(tmp_path, MemorySecrets())
    saved = instance.create_profile(create("A"))
    instance.activate_profile(
        "main",
        ProfileActivation(
            profile_id=saved.id, expected_profile_revision=1, expected_slot_revision=0
        ),
    )
    instance.rename_profile(saved.id, ProfileRename(name="B", expected_revision=1))
    view = next(item for item in instance.views() if item.slot == "main")
    assert (view.profile_name, view.profile_outdated) == ("B", False)


def test_f13_a_newer_builds_markers_survive_an_ordinary_save(tmp_path: Path) -> None:
    """While the region is read-only, the markers that name its items are read-only too."""
    instance = manager(tmp_path, MemorySecrets())
    instance.create_profile(create("A"))
    document = save_document(tmp_path)
    document["connection_profiles"]["schema_version"] = 99
    document["active_profiles"] = {"main": {"id": "01FUTURE", "revision": 7}}
    (tmp_path / "engines.json").write_text(json.dumps(document), encoding="utf-8")
    restarted = manager(tmp_path, MemorySecrets())
    restarted.update(
        "system1", EngineUpdate(kind="openai", base_url="https://s1.test/v1", model="m")
    )
    after = save_document(tmp_path)
    assert after["active_profiles"] == {"main": {"id": "01FUTURE", "revision": 7}}
    assert after["connection_profiles"]["schema_version"] == 99


def test_f14_a_crash_before_the_replaced_key_is_erased_still_cleans_it_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reference an update replaces is journaled before the publish, so a crash keeps it."""
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    saved = instance.create_profile(create("A"))
    old = _ref(instance, saved.id) or ""
    monkeypatch.setattr(EngineManager, "_reclaim", lambda *args: None)  # the process dies here
    instance.update_profile(
        saved.id,
        ProfileUpdate(
            base_url="https://one.test/v1",
            model="model-a",
            credential=provided("key-2"),
            expected_revision=1,
        ),
    )
    new = _ref(instance, saved.id) or ""
    assert new != old
    assert stored(secrets, old) == "key-1", "the replaced key is still in the vault for now"
    manager(tmp_path, secrets)  # the next start finishes the journaled cleanup
    assert old not in secrets.data
    assert stored(secrets, new) == "key-2"


def test_f15_a_failed_journal_cleanup_does_not_report_a_lost_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once the file is published the save happened; a journal unlink cannot undo the answer."""
    instance = manager(tmp_path, MemorySecrets())

    def refuse(ref: str) -> None:
        raise OSError("the journal cannot be unlinked")

    monkeypatch.setattr(instance._journal, "settle", refuse)
    saved = instance.create_profile(create("A"))
    assert [item.id for item in instance.profiles().items] == [saved.id]
    assert save_document(tmp_path)["connection_profiles"]["items"][0]["id"] == saved.id


def test_f16_a_saved_item_this_build_cannot_read_is_kept_in_the_file(tmp_path: Path) -> None:
    """Skipping a broken item is a read; the next save must not turn it into a delete."""
    instance = manager(tmp_path, MemorySecrets())
    instance.create_profile(create("A"))
    document = save_document(tmp_path)
    broken = {"id": "01BROKEN", "name": 5}
    document["connection_profiles"]["items"].append(broken)
    (tmp_path / "engines.json").write_text(json.dumps(document), encoding="utf-8")
    restarted = manager(tmp_path, MemorySecrets())
    assert restarted.profiles().problems, "the broken item is reported"
    restarted.create_profile(create("B"))
    items = save_document(tmp_path)["connection_profiles"]["items"]
    assert broken in items
    assert len(items) == 3


def test_f17_a_replay_still_stands_after_the_connections_key_was_replaced(tmp_path: Path) -> None:
    """The record's reference was reclaimed, so its absence is not proof the key changed."""
    instance = manager(tmp_path, MemorySecrets())
    first = instance.create_profile(create("A", credential=provided("key-1")), idempotency_key="k")
    instance.update_profile(
        first.id,
        ProfileUpdate(
            base_url="https://one.test/v1",
            model="model-a",
            credential=provided("key-2"),
            expected_revision=1,
        ),
    )
    replayed = instance.create_profile(
        create("A", credential=provided("key-1")), idempotency_key="k"
    )
    assert replayed.id == first.id


# -- Third review round: F15 continuation, F18, F19 --------------------------------------


def test_f18_a_rename_keeps_an_outdated_marker_where_the_slot_left_it(tmp_path: Path) -> None:
    """Renaming an updated connection must not report the slot as running the new revision."""
    instance = manager(tmp_path, MemorySecrets())
    saved = instance.create_profile(create("A"))
    instance.activate_profile(
        "main",
        ProfileActivation(
            profile_id=saved.id, expected_profile_revision=1, expected_slot_revision=0
        ),
    )
    instance.update_profile(
        saved.id,
        ProfileUpdate(
            base_url="https://two.test/v1",
            model="model-b",
            credential=provided("key-2"),
            expected_revision=1,
        ),
    )
    assert next(item for item in instance.views() if item.slot == "main").profile_outdated is True
    instance.rename_profile(saved.id, ProfileRename(name="B", expected_revision=2))
    view = next(item for item in instance.views() if item.slot == "main")
    assert (view.profile_name, view.profile_outdated) == ("B", True)


def test_f19_a_save_into_a_missing_directory_creates_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fresh install has no data directory yet, and its first save must still succeed.

    ``PPMA_OWNER_TOKEN`` is what makes this the reported case: the token comes from the
    environment, so nothing else has created the data directory before the first save.
    """
    monkeypatch.setenv("PPMA_OWNER_TOKEN", "t" * 40)
    path = tmp_path / "unmade" / "engines.json"
    instance = EngineManager(path=path, secrets=MemorySecrets())
    instance._build = Recorder()  # type: ignore[method-assign]
    instance.update(
        "system1", EngineUpdate(kind="openai", base_url="https://s1.test/v1", model="m")
    )
    assert path.exists(), "the save created the directory it writes into"
    restarted = EngineManager(path=path, secrets=MemorySecrets())
    assert next(item for item in restarted.views() if item.slot == "system1").model == "m"


def test_f15_a_delete_whose_journal_cannot_be_written_still_deletes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tombstone is what a later start reads, so a journal failure cannot undo a delete."""
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    saved = instance.create_profile(create("A"))
    ref = _ref(instance, saved.id) or ""

    def refuse(*args: object, **kwargs: object) -> None:
        raise OSError("the journal is unwritable")

    monkeypatch.setattr(instance._journal, "record", refuse)
    monkeypatch.setattr(instance._journal, "settle", refuse)
    outcome = instance.delete_profile(saved.id, 1)
    assert outcome.status == "deleted"
    assert instance.profiles().items == []
    assert ref not in secrets.data, "the credential is erased even without a journal"
    assert save_document(tmp_path)["connection_profiles"]["deletions"] == {}


# -- Fourth review round: F20, F21, F22 --------------------------------------------------


class ReadOnlyAccount(MemorySecrets):
    """A vault that refuses to re-save one account, as an un-unlocked keychain does."""

    def __init__(self, data: dict[str, str], account: str) -> None:
        super().__init__(data)
        self.account = account

    def set(self, account: str, secret: str) -> None:
        if account == self.account:
            raise RuntimeError("keychain refused the credential")
        super().set(account, secret)


def test_f20_a_copy_reads_a_plain_slot_key_the_load_could_not_rewrite(tmp_path: Path) -> None:
    """A pre-#936 plain entry is still the slot's own key for the file's URL (#1464 F20).

    The load rewrites such an entry in the bound form, but a vault that refuses that rewrite keeps
    the plain one, and the slot goes on using it. Copying it must read the entry as the slot does,
    or the owner is told to retype a key that is already there.
    """
    secrets = ReadOnlyAccount({"main": "legacy-key"}, "main")
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {
                    "main": {
                        "kind": "openai",
                        "base_url": "https://one.test/v1",
                        "model": "model-a",
                    },
                    "system1": {"kind": None},
                },
            }
        )
    )
    instance = EngineManager(path=path, secrets=secrets)
    instance._build = Recorder()  # type: ignore[method-assign]
    view = next(item for item in instance.views() if item.slot == "main")
    assert view.has_api_key, "the slot itself reads the plain entry"
    saved = instance.create_profile(
        create(
            "Copy",
            credential=SlotCredential(
                kind="slot", slot="main", expected_slot_revision=view.settings_revision
            ),
        )
    )
    assert saved.credential_state == "present"
    assert stored(secrets, _ref(instance, saved.id) or "") == "legacy-key"
    # The copy reads, it never writes: the plain entry is left for the next load to bind.
    assert secrets.data["main"] == "legacy-key"


def test_f21_a_key_a_broken_item_still_names_is_never_erased(tmp_path: Path) -> None:
    """An unreadable saved connection keeps its credential: the file still names it (#1464 F21).

    Recovery erases the references nothing names, so "names" has to include an item this build
    could not validate but writes back verbatim (F16).
    """
    secrets = MemorySecrets()
    ref = "profile:01BROKEN:credential:01REV"
    secrets.set(ref, pack_credential("https://one.test/v1", "kept"))
    journal = CredentialJournal(CredentialJournal.path_for(tmp_path / "engines.json"))
    journal.record(JournalEntry(ref=ref, state="writing", base_url="https://one.test/v1", at=_at()))
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": None}, "system1": {"kind": None}},
                "connection_profiles": {
                    "schema_version": 1,
                    "revision": 1,
                    # No id: this build cannot read it, and keeps it in the file as it stands.
                    "items": [{"id": "", "name": "broken", "credential_ref": ref}],
                },
            }
        )
    )
    instance = manager(tmp_path, secrets)
    assert ref in secrets.data, "a key an unreadable saved connection names is still in use"
    assert instance.profiles().problems
    assert not journal.path.exists(), "the entry is settled: the file is the record"


def test_f22_an_unreadable_journal_never_erases_and_never_saves(tmp_path: Path) -> None:
    """A journal this build cannot read is not "nothing pending" (#1464 F22).

    Erasing then would be guessing; saving a key with no journal entry would leave a key no
    recovery can find. The delete tombstone is the file's own record and still finishes.
    """
    secrets = MemorySecrets()
    journal = CredentialJournal(CredentialJournal.path_for(tmp_path / "engines.json"))
    journal.path.parent.mkdir(parents=True, exist_ok=True)
    journal.path.write_text('{"entries": [', encoding="utf-8")
    gone = "profile:01GONE:credential:01REV"
    secrets.set(gone, pack_credential("https://one.test/v1", "gone"))
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {"main": {"kind": None}, "system1": {"kind": None}},
                "connection_profiles": {
                    "schema_version": 1,
                    "revision": 1,
                    "items": [],
                    "deletions": {
                        "01GONE": {
                            "id": "01GONE",
                            "credential_ref": gone,
                            "requested_at": _at(),
                        }
                    },
                },
            }
        )
    )
    instance = manager(tmp_path, secrets)
    assert gone not in secrets.data, "a tombstone is finished even with the journal unreadable"
    with pytest.raises(ProfileUnavailable):
        instance.create_profile(create("A"))
    assert instance.profiles().items == [], "nothing was published, so nothing was saved"


def test_f22_a_corrupt_journal_is_a_503_on_the_route_never_a_500(tmp_path: Path) -> None:
    """The route says the key could not be journaled; it never leaks the file's own error."""
    journal = CredentialJournal(CredentialJournal.path_for(tmp_path / "engines.json"))
    journal.path.parent.mkdir(parents=True, exist_ok=True)
    journal.path.write_text("not a journal at all", encoding="utf-8")
    client, instance = _client(tmp_path, MemorySecrets())
    headers = {"X-PPMA-Setup-Token": instance.setup_token}
    response = client.post(
        "/_local/engine-profiles", json=create("A").model_dump(), headers=headers
    )
    assert response.status_code == 503, response.text
    assert "journal" in response.json()["detail"]
    assert "key-1" not in response.text


# -- Fifth review round: F27, F28 --------------------------------------------------------


def test_f27_a_marker_for_an_item_this_build_cannot_read_is_kept(tmp_path: Path) -> None:
    """A preserved item still names what its slot runs, and the marker survives the next save."""
    instance = manager(tmp_path, MemorySecrets())
    activated = instance.create_profile(create("A"))
    instance.activate_profile(
        "main",
        ProfileActivation(
            profile_id=activated.id, expected_profile_revision=1, expected_slot_revision=0
        ),
    )
    document = save_document(tmp_path)
    # Readable name, unreadable timestamp: this build keeps the item but cannot parse it (F5).
    document["connection_profiles"]["items"][0]["created_at"] = "not a time"
    (tmp_path / "engines.json").write_text(json.dumps(document), encoding="utf-8")
    restarted = manager(tmp_path, MemorySecrets())
    view = restarted.views()[0]
    assert (view.profile_id, view.profile_name) == (activated.id, "A"), (
        "the slot still names the connection it runs"
    )
    active = restarted.profiles().active["main"]
    assert active is not None
    assert (active.id, active.name) == (activated.id, "A")
    restarted.set_trust("main", TrustUpdate(trust="local"))
    assert save_document(tmp_path)["active_profiles"]["main"]["id"] == activated.id, (
        "and the next save does not forget it"
    )


def test_f28_a_readable_item_this_build_cannot_hold_is_kept_in_the_file(tmp_path: Path) -> None:
    """A repeated id skips the item for reading; it is still the owner's saved connection."""
    instance = manager(tmp_path, MemorySecrets())
    instance.create_profile(create("A"))
    document = save_document(tmp_path)
    items = document["connection_profiles"]["items"]
    duplicate = {**items[0], "name": "A twice"}
    items.append(duplicate)
    (tmp_path / "engines.json").write_text(json.dumps(document), encoding="utf-8")
    restarted = manager(tmp_path, MemorySecrets())
    assert any("cannot hold it" in problem for problem in restarted.profiles().problems)
    restarted.update(
        "main", EngineUpdate(kind="openai", base_url="https://one.test/v1", model="model-a")
    )
    kept = save_document(tmp_path)["connection_profiles"]["items"]
    assert duplicate in kept, "an item this build cannot hold is never deleted by a save"


def test_f28_an_item_beyond_the_cap_is_kept_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same rule for an entry past the cap: reading one fewer must not delete one."""
    instance = manager(tmp_path, MemorySecrets())
    instance.create_profile(create("A"))
    instance.create_profile(create("B", base_url="https://two.test/v1"))
    monkeypatch.setattr("ppma.bootstrap.engine_profiles.MAX_PROFILES", 1)
    restarted = manager(tmp_path, MemorySecrets())
    assert len(restarted.profiles().items) == 1, "only one is read at this cap"
    restarted.update(
        "main", EngineUpdate(kind="openai", base_url="https://one.test/v1", model="model-a")
    )
    items = save_document(tmp_path)["connection_profiles"]["items"]
    assert len(items) == 2, "the entry past the cap stays in the file"


# -- F31 --------------------------------------------------------------------------------


def test_f31_a_file_that_fails_after_the_profiles_still_reads_them(tmp_path: Path) -> None:
    """One corrupt region elsewhere may not read as "no saved connections" on the next write.

    The connections are read before the region that fails, so the page still lists them, and a
    write republishes exactly those — the region that failed is what the file put back verbatim,
    so the emptiness the failure left behind never reaches the file (#1464 F31, F46).
    """
    instance = manager(tmp_path, MemorySecrets())
    saved = instance.create_profile(create("A"))
    document = save_document(tmp_path)
    # The region the file is read for first is fine; the one after it is not.
    document["dispatch_models"] = {"claude-code": ""}
    (tmp_path / "engines.json").write_text(json.dumps(document), encoding="utf-8")
    restarted = manager(tmp_path, MemorySecrets())
    assert [item.id for item in restarted.profiles().items] == [saved.id], (
        "the connections are read before the region that fails (#1464 F31)"
    )
    # A settings save composes the whole document, so it must carry them, not drop them.
    restarted.update(
        "system1", EngineUpdate(kind="openai", base_url="https://s1.test/v1", model="m")
    )
    after = save_document(tmp_path)
    assert [item["id"] for item in after["connection_profiles"]["items"]] == [saved.id]
    assert after["active_profiles"] == {"main": None, "system1": None}


def test_f31_a_write_on_a_file_that_did_not_load_is_refused(tmp_path: Path) -> None:
    """A document this build could not read is never written over: that would drop what it hid."""
    instance = manager(tmp_path, MemorySecrets())
    instance.create_profile(create("A"))
    document = save_document(tmp_path)
    document["slots"] = "not the slot map"
    (tmp_path / "engines.json").write_text(json.dumps(document), encoding="utf-8")
    restarted = manager(tmp_path, MemorySecrets())
    before = save_document(tmp_path)
    with pytest.raises(ProfileUnavailable):
        restarted.create_profile(create("B"))
    assert save_document(tmp_path) == before, "the refused write leaves the file exactly as it was"


# -- F33 --------------------------------------------------------------------------------


def test_f33_an_activation_replay_answers_the_revisions_it_was_asked_for(tmp_path: Path) -> None:
    """A key reused for another revision is another request, not a stale answer."""
    instance = manager(tmp_path, MemorySecrets(), Recorder())
    saved = instance.create_profile(create("A"))
    key = "9" * 32

    def ask(profile_revision: int, slot_revision: int) -> Any:
        return instance.activate_profile(
            "main",
            ProfileActivation(
                profile_id=saved.id,
                expected_profile_revision=profile_revision,
                expected_slot_revision=slot_revision,
            ),
            key,
        )

    first = ask(1, 0)
    # The same key for the same request is still a replay, not a second switch.
    again = ask(1, 0)
    assert again.settings_revision == first.settings_revision
    assert instance._slot_revisions["main"] == first.settings_revision
    # The same key asking for another slot revision is a different request (#1464 F33).
    with pytest.raises(ProfileConflict):
        instance.activate_profile(
            "main",
            ProfileActivation(
                profile_id=saved.id,
                expected_profile_revision=1,
                expected_slot_revision=first.settings_revision + 5,
            ),
            key,
        )
    with pytest.raises(ProfileConflict):
        instance.activate_profile(
            "main",
            ProfileActivation(
                profile_id=saved.id,
                expected_profile_revision=2,
                expected_slot_revision=first.settings_revision,
            ),
            key,
        )


# -- F35 --------------------------------------------------------------------------------


def test_f35_an_activation_on_a_file_that_did_not_load_is_refused(tmp_path: Path) -> None:
    """Switching composes the whole document too, so it is refused on a file that did not load."""
    secrets = MemorySecrets()
    instance = manager(tmp_path, secrets)
    saved = instance.create_profile(create("A"))
    document = save_document(tmp_path)
    # The connections are read before the region that fails, so this one is still offered.
    document["slots"] = "not the slot map"
    (tmp_path / "engines.json").write_text(json.dumps(document), encoding="utf-8")
    restarted = manager(tmp_path, secrets)
    assert [item.id for item in restarted.profiles().items] == [saved.id], (
        "the panel offers the connection, so its button is reachable (#1464 F35)"
    )
    before = save_document(tmp_path)
    with pytest.raises(ProfileUnavailable):
        restarted.activate_profile(
            "main",
            ProfileActivation(
                profile_id=saved.id,
                expected_profile_revision=1,
                expected_slot_revision=0,
            ),
        )
    assert save_document(tmp_path) == before, "the refused switch leaves the file exactly as it was"


# -- F39 --------------------------------------------------------------------------------


def test_f39_a_create_replay_answers_the_revisions_it_was_asked_for(tmp_path: Path) -> None:
    """One key asking for another slot revision is another request, not a stale replay."""
    instance = manager(tmp_path, MemorySecrets(), Recorder())
    view = instance.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url="https://one.test/v1",
            model="model-a",
            api_key="key-1",
        ),
    )
    key = "f" * 32

    def ask(slot_revision: int) -> Any:
        return instance.create_profile(
            create(
                "Copy",
                credential=SlotCredential(
                    kind="slot", slot="main", expected_slot_revision=slot_revision
                ),
            ),
            idempotency_key=key,
        )

    first = ask(view.settings_revision)
    again = ask(view.settings_revision)
    assert again.id == first.id, "the same request still replays its own result"
    with pytest.raises(ProfileConflict):
        ask(view.settings_revision + 1)


# -- Review round 10: F41, F42 --------------------------------------------------------------


def test_f41_a_key_reused_for_another_operation_keeps_the_first_answers(tmp_path: Path) -> None:
    """One idempotency key names one request, not one key for the whole store (#1464 F41).

    The store keeps records per key *and* operation, so a client that reuses a key for a create
    and then for an activation still gets each answer replayed instead of losing the first.
    """
    instance = manager(tmp_path, MemorySecrets(), Recorder())
    view = instance.update(
        "main",
        EngineUpdate(
            kind="openai", base_url="https://one.test/v1", model="model-a", api_key="key-1"
        ),
    )
    key = "a" * 32
    created = instance.create_profile(create("Work"), idempotency_key=key)
    instance.activate_profile(
        "main",
        ProfileActivation(
            profile_id=created.id,
            expected_profile_revision=created.revision,
            expected_slot_revision=view.settings_revision,
        ),
        idempotency_key=key,
    )
    again = instance.create_profile(create("Work"), idempotency_key=key)
    assert again.id == created.id, "the create still replays its own connection"
    assert [item.id for item in instance.profiles().items] == [created.id], "nothing was created"


def test_f42_a_journal_of_another_shape_is_a_refusal_not_an_empty_journal(
    tmp_path: Path,
) -> None:
    """A journal that parses into an unknown shape is not "nothing pending" (#1464 F42).

    Reading it as empty and then rewriting it from that view would drop every reference it holds,
    leaving keys no recovery can find. The save is refused and the file is left exactly as it was.
    """
    journal = CredentialJournal(CredentialJournal.path_for(tmp_path / "engines.json"))
    journal.path.parent.mkdir(parents=True, exist_ok=True)
    journal.path.write_text(json.dumps({"entries": []}), encoding="utf-8")
    before = journal.path.read_bytes()
    instance = manager(tmp_path, MemorySecrets())
    with pytest.raises(ProfileUnavailable):
        instance.create_profile(create("A"))
    assert journal.path.read_bytes() == before, "the journal it could not read is never replaced"
    assert instance.profiles().items == []


def test_f42_an_entry_this_build_cannot_parse_is_carried_through_the_next_write(
    tmp_path: Path,
) -> None:
    """An entry that fails validation is not acted on, and never dropped (#1464 F42).

    It may name a key a newer build still has to erase, so every write keeps it verbatim; only the
    reference being settled is removed.
    """
    journal = CredentialJournal(CredentialJournal.path_for(tmp_path / "engines.json"))
    journal.path.parent.mkdir(parents=True, exist_ok=True)
    unknowable = {"ref": "profile:01X:credential:01Y", "state": "someday"}
    journal.path.write_text(
        json.dumps(
            {
                "version": 2,
                "pending": [
                    unknowable,
                    {"ref": "profile:01A:credential:01B", "state": "writing", "at": _at()},
                ],
            }
        ),
        encoding="utf-8",
    )
    assert [entry.ref for entry in journal.entries()] == ["profile:01A:credential:01B"], (
        "only the entry this build can validate is acted on"
    )
    journal.settle("profile:01A:credential:01B")
    written = json.loads(journal.path.read_text(encoding="utf-8"))
    assert written["pending"] == [unknowable], "the entry it cannot read is kept verbatim"


# -- Review round 11: F44 ---------------------------------------------------------------


def test_f44_activating_a_connection_restores_the_purpose_route_the_slot_lost(
    tmp_path: Path,
) -> None:
    """A route kept across a Disconnect comes back when a connection fills the slot (#1464 F44).

    ``update()`` clears the runtime route while the slot has no engine and ``_purposes`` keeps it
    for the reconnect; activating a saved connection is the other way back, so it has to put the
    route back too, or the panel would name a route nothing follows.
    """
    instance = manager(tmp_path, MemorySecrets())
    instance.update(
        "system1", EngineUpdate(kind="openai", base_url="https://s1.test/v1", model="m")
    )
    instance.set_purpose("extract", PurposeRouteUpdate(slot="system1", effort="low"))
    assert instance.agent._purpose_routes["extract"] == ("system1", "low", None)
    instance.update("system1", EngineUpdate(kind=None))
    assert "extract" not in instance.agent._purpose_routes, "a disconnected slot routes nothing"
    assert instance._purposes["extract"]["slot"] == "system1", (
        "the route is still saved for the reconnect"
    )
    saved = instance.create_profile(create("Later", base_url="https://s1.test/v1", model="m"))
    current = next(item for item in instance.views() if item.slot == "system1")
    instance.activate_profile(
        "system1",
        ProfileActivation(
            profile_id=saved.id,
            expected_profile_revision=1,
            expected_slot_revision=current.settings_revision,
        ),
    )
    assert instance.agent._purpose_routes["extract"] == ("system1", "low", None), (
        "the connection gave the slot an engine, so the saved route applies again"
    )


# -- F46 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "unreadable",
    ["{not json at all", "[]", '"a string at the root"'],
    ids=["invalid json", "root is not an object", "root is a string"],
)
def test_f46_an_ordinary_save_on_a_file_that_did_not_load_is_refused(
    tmp_path: Path, unreadable: str
) -> None:
    """A slot save composes the whole document, so it may not publish over a file it cannot read.

    A root that does not parse, or that is not an object, names no region at all — there is
    nothing to carry, so the save would publish an empty saved-connections region over however
    many the file holds.
    """
    instance = manager(tmp_path, MemorySecrets())
    saved = instance.create_profile(create("A"))
    path = tmp_path / "engines.json"
    path.write_text(unreadable, encoding="utf-8")
    restarted = manager(tmp_path, MemorySecrets())
    assert restarted.profiles().items == [], "the failed load read no connection"

    with pytest.raises(ProfileUnavailable):
        restarted.update(
            "system1", EngineUpdate(kind="openai", base_url="https://s1.test/v1", model="m")
        )
    assert path.read_text(encoding="utf-8") == unreadable, (
        f"the refused save leaves the file exactly as it was, keeping {saved.id} (#1464 F46)"
    )


def test_f46_a_version_this_build_does_not_know_keeps_the_regions_it_names(tmp_path: Path) -> None:
    """A readable object still says what its regions are: the write puts those bytes back.

    The same rule main applies to ``chains`` (F4): a newer file's saved connections, markers and
    slot revisions survive the ordinary save that repairs something else, instead of being
    replaced by this build's empty ones (#1464 F46).
    """
    instance = manager(tmp_path, MemorySecrets())
    saved = instance.create_profile(create("A"))
    document = save_document(tmp_path)
    newer = {
        "version": 7,
        "slots": document["slots"],
        "connection_profiles": document["connection_profiles"],
        "active_profiles": {"main": {"id": saved.id, "revision": 3}, "system1": None},
        "slot_revisions": {"main": 9, "system1": 2},
    }
    path = tmp_path / "engines.json"
    path.write_text(json.dumps(newer), encoding="utf-8")
    restarted = manager(tmp_path, MemorySecrets())
    assert restarted.profiles().items == [], "a newer file is never read as this version"

    restarted.update("main", EngineUpdate(kind="claude-code"))
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["version"] == 1, "the write is this build's document"
    assert on_disk["connection_profiles"] == newer["connection_profiles"], (
        "the region is carried verbatim, not replaced by this build's empty one (#1464 F46)"
    )
    assert on_disk["active_profiles"] == newer["active_profiles"], "the markers survive too"
    assert on_disk["slot_revisions"] == newer["slot_revisions"], "and so do the revisions"


def test_f46_a_save_on_a_file_that_did_not_load_is_a_503_on_the_route(tmp_path: Path) -> None:
    """The owner is told the settings could not be read; the file is never written over."""
    instance = manager(tmp_path, MemorySecrets())
    instance.create_profile(create("A"))
    path = tmp_path / "engines.json"
    path.write_text("{not json at all", encoding="utf-8")
    client, restarted = _client(tmp_path, MemorySecrets())
    headers = {"X-PPMA-Setup-Token": restarted.setup_token}
    response = client.put(
        "/_local/engines/system1",
        json={"kind": "openai", "base_url": "https://s1.test/v1", "model": "m"},
        headers=headers,
    )
    assert response.status_code == 503, response.text
    assert "could not be read" in response.json()["detail"]
    assert path.read_text(encoding="utf-8") == "{not json at all"


def test_f1_tier_wired_end_to_end_through_engine_manager(tmp_path: Path) -> None:
    """Finding F1: Declared tier flows through EngineUpdate, activate, and _dispatch_base."""
    instance = manager(tmp_path, MemorySecrets())
    view = instance.create_profile(create("Fast", tier=2))
    assert view.tier == 2

    # Activate profile onto main slot
    instance.activate_profile(
        "main",
        ProfileActivation(
            profile_id=view.id,
            expected_profile_revision=view.revision,
            expected_slot_revision=0,
        ),
    )
    assert instance._view("main").tier == 2
    cand = next(c for c in instance._dispatch_base() if c.id == "main")
    assert cand.tier == 2

    # Direct slot update with tier
    instance.update(
        "main",
        EngineUpdate(
            kind="openai",
            base_url="https://one.test/v1",
            model="model-b",
            tier=1,
        ),
    )
    assert instance._view("main").tier == 1
    cand = next(c for c in instance._dispatch_base() if c.id == "main")
    assert cand.tier == 1

    # Reload from disk preserves tier in config and candidate
    restarted = manager(tmp_path, MemorySecrets())
    assert restarted._view("main").tier == 1
    reloaded_cand = next(c for c in restarted._dispatch_base() if c.id == "main")
    assert reloaded_cand.tier == 1


def test_f10_tier_changed_moves_settings_revision(tmp_path: Path) -> None:
    """Finding F10: Changing tier moves slot revision without clearing saved marker."""
    instance = manager(tmp_path, MemorySecrets())
    instance.update(
        "main",
        EngineUpdate(kind="openai", base_url="https://one.test/v1", model="m", tier=1),
    )
    rev1 = instance._view("main").settings_revision
    # Save with different tier
    instance.update(
        "main",
        EngineUpdate(kind="openai", base_url="https://one.test/v1", model="m", tier=2),
    )
    assert instance._view("main").settings_revision == rev1 + 1
    assert instance._view("main").tier == 2


def test_f13_create_profile_omitted_tier_matches_legacy_fingerprint(tmp_path: Path) -> None:
    """Finding F13: Omitted tier produces legacy fingerprint without 'tier' key."""
    instance = manager(tmp_path, MemorySecrets())
    raw_fingerprint = instance._fingerprint(
        {
            "name": "a",
            "base_url": "https://one.test/v1",
            "model": "model-a",
            "allow_insecure_http": False,
            "credential": instance._credential_shape(provided("key-1")),
        }
    )
    # create with tier=None should match raw_fingerprint
    v = instance.create_profile(create("a", tier=None), idempotency_key="legacy-key")
    replay = instance._replay_create("legacy-key", raw_fingerprint, provided("key-1"))
    assert replay is not None
    assert replay.id == v.id


def test_f3_update_profile_preserves_tier_when_omitted(tmp_path: Path) -> None:
    """Finding F3: Updating a profile preserves record.tier when change.tier is omitted."""
    instance = manager(tmp_path, MemorySecrets())
    view = instance.create_profile(create("WithTier", tier=2))
    assert view.tier == 2

    # ProfileUpdate omitting tier (tier not in model_fields_set) preserves tier=2
    updated = instance.update_profile(
        view.id,
        ProfileUpdate(
            base_url="https://two.test/v1",
            model="model-2",
            credential=provided("key-2"),
            expected_revision=view.revision,
        ),
    )
    assert updated.tier == 2

    # Explicit null tier clears it
    cleared = instance.update_profile(
        view.id,
        ProfileUpdate(
            base_url="https://two.test/v1",
            model="model-2",
            credential=provided("key-2"),
            expected_revision=updated.revision,
            tier=None,
        ),
    )
    assert cleared.tier is None


def test_f6_create_profile_fingerprint_includes_tier(tmp_path: Path) -> None:
    """Finding F6: create_profile idempotency fingerprint includes tier."""
    instance = manager(tmp_path, MemorySecrets())
    key = "idem-tier-test"
    v1 = instance.create_profile(create("Conn", tier=1), idempotency_key=key)
    assert v1.tier == 1

    # Same key with identical content replays cleanly
    replay = instance.create_profile(create("Conn", tier=1), idempotency_key=key)
    assert replay.id == v1.id

    # Same key with different tier raises conflict
    with pytest.raises(ProfileConflict):
        instance.create_profile(create("Conn", tier=2), idempotency_key=key)


def test_f16_invalid_stored_tier_ignored_without_aborting_slot_load(tmp_path: Path) -> None:
    """Finding F16: Invalid stored tier values do not abort slot loading."""
    path = tmp_path / "engines.json"
    document = {
        "version": 1,
        "slots": {
            "main": {
                "kind": "openai",
                "base_url": "https://one.test/v1",
                "model": "model-1",
                "tier": 5,
            },
            "system1": {
                "kind": "openai",
                "base_url": "https://two.test/v1",
                "model": "model-2",
                "tier": "invalid-str",
            },
        },
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    instance = EngineManager(path=path, secrets=MemorySecrets())
    views = {v.slot: v for v in instance.views()}
    assert views["main"].tier is None
    assert views["main"].model == "model-1"
    assert views["system1"].tier is None
    assert views["system1"].model == "model-2"


def test_f17_dispatch_base_populates_detected_tier_from_cache(tmp_path: Path) -> None:
    """Finding F17: _dispatch_base populates detected_tier from detected cache."""
    from ppma.hyper_agent.adapters.harnesses.roster import (
        clear_detected_tiers,
        record_detected_tier,
    )
    from ppma.hyper_agent.ports.types import EngineIdentity

    clear_detected_tiers()
    try:
        record_detected_tier(EngineIdentity(provider="ollama", model="qwen2.5:72b"), 2)
        instance = manager(tmp_path, MemorySecrets())
        instance.update(
            "main",
            EngineUpdate(kind="openai", base_url="https://one.test/v1", model="qwen2.5:72b"),
        )
        candidates = instance._dispatch_base()
        main_cand = next(c for c in candidates if c.id == "main")
        assert main_cand.detected_tier == 2
    finally:
        clear_detected_tiers()
