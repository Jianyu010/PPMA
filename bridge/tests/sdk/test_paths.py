"""The fixed per-user data directory and its test override."""

from pathlib import Path

from ppma_bridge.sdk import DATA_ROOT_ENV, Store, app_data_dir


def test_default_is_the_fixed_per_user_place() -> None:
    assert app_data_dir("diet", env={}) == Path.home() / ".local/share/ppma-suite/diet"


def test_the_root_can_be_moved_for_tests(tmp_path: Path) -> None:
    assert app_data_dir("mail", env={DATA_ROOT_ENV: str(tmp_path)}) == tmp_path / "mail"


def test_a_fresh_data_dir_is_created_by_the_runtime_store(tmp_path: Path) -> None:
    """An app may hand the runtime a path under a data dir that does not exist yet."""
    path = app_data_dir("calendar", env={DATA_ROOT_ENV: str(tmp_path / "fresh")}) / "calendar.db"
    store = Store(path)
    try:
        assert path.is_file()
    finally:
        store.close()
