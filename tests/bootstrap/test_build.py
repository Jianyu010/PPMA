"""``bootstrap.build`` and the ``ppma serve`` flags: validation, defaults, the calibration file."""

from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import build, load_calibration
from ppma.cli import main
from ppma.core.decisions import CommandDraft


def _draft(type_: str) -> CommandDraft:
    return CommandDraft(
        target="notes", type=type_, args={}, confidence=0.9, calibrated=False, rationale="r"
    )


def test_load_calibration_reads_default_and_per_type(tmp_path: Path) -> None:
    path = tmp_path / "calibration.toml"
    path.write_text('default = 0.6\n[per_type]\n"ui.notify" = 0.9\n', encoding="utf-8")
    calibrator = load_calibration(path)
    assert calibrator.calibrate(_draft("ui.notify")) == 0.9
    assert calibrator.calibrate(_draft("calendar.add_block")) == 0.6


def test_load_calibration_rejects_out_of_range_values(tmp_path: Path) -> None:
    path = tmp_path / "calibration.toml"
    path.write_text('default = 0.6\n[per_type]\n"ui.notify" = 1.5\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"\[0, 1\]|between|range|confidence"):
        load_calibration(path)


def test_build_openai_without_base_url_is_a_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PPMA_LLM_BASE_URL", raising=False)
    with pytest.raises(ValueError, match="PPMA_LLM_BASE_URL"):
        build("demo", sandbox_root=tmp_path, agent="openai")


def test_build_replay_does_not_require_a_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PPMA_LLM_BASE_URL", raising=False)
    (tmp_path / "take.json").write_text('{"version": 1, "records": []}', encoding="utf-8")
    app = build(
        "demo",
        sandbox_root=tmp_path / "sandbox",
        agent="openai",
        inference="replay",
        cassette=tmp_path / "take.json",
    )
    assert app is not None


@pytest.mark.parametrize("inference", ["record", "replay"])
def test_build_record_and_replay_require_a_cassette(tmp_path: Path, inference: str) -> None:
    with pytest.raises(ValueError, match="cassette"):
        build("demo", sandbox_root=tmp_path, inference=inference)


def test_build_rejects_unknown_inference_agent_and_profile(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="inference"):
        build("demo", sandbox_root=tmp_path, inference="builtin")
    with pytest.raises(ValueError, match="agent"):
        build("fake", sandbox_root=tmp_path, agent="legacy")
    with pytest.raises(ValueError, match="profile"):
        build("nope", sandbox_root=tmp_path)


def test_build_explicit_settle_timeout_overrides_the_default(tmp_path: Path) -> None:
    app = build("demo", sandbox_root=tmp_path, settle_timeout=12.5)
    assert float(app.state.demo.current.clock.settle_timeout) == 12.5


@pytest.mark.parametrize("seconds", [0.0, -1.0])
def test_build_rejects_a_non_positive_settle_timeout(tmp_path: Path, seconds: float) -> None:
    with pytest.raises(ValueError, match="settle_timeout"):
        build("demo", sandbox_root=tmp_path, settle_timeout=seconds)


# ----------------------------------------------------------------- CLI


@pytest.mark.parametrize("inference", ["record", "replay"])
def test_cli_record_and_replay_require_a_cassette(inference: str) -> None:
    with pytest.raises(SystemExit) as info:
        main(["serve", "--profile", "demo", "--inference", inference])
    assert info.value.code == 2


def test_cli_rejects_the_removed_legacy_flags() -> None:
    for argv in (
        ["serve", "--core", "legacy"],
        ["serve", "--inference", "builtin"],
        ["serve", "--inference-fixtures", "x.json"],
        ["serve", "--intake-batch-size", "3"],
    ):
        with pytest.raises(SystemExit) as info:
            main(argv)
        assert info.value.code == 2, argv


def test_cli_settle_timeout_non_positive_exits_two() -> None:
    with pytest.raises(SystemExit) as info:
        main(["serve", "--profile", "demo", "--settle-timeout", "0"])
    assert info.value.code == 2


def test_cli_settle_timeout_threads_through(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    import ppma.cli as cli

    seen: dict[str, Any] = {}

    def fake_build(profile: str, **kwargs: Any) -> Any:
        seen.update(kwargs, profile=profile)
        return object()

    monkeypatch.setattr(cli, "build", fake_build)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    assert cli.main(["serve", "--profile", "demo", "--settle-timeout", "7.5"]) == 0
    assert seen["settle_timeout"] == 7.5
    assert seen["profile"] == "demo"


@pytest.mark.anyio
async def test_build_wires_strict_auth_with_the_owner_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.api import helpers

    owner = "owner-secret-0123456789abcdefghijklmnop"
    monkeypatch.setenv("PPMA_OWNER_TOKEN", owner)
    app = build("fake", sandbox_root=tmp_path, auth="strict")
    async with app.router.lifespan_context(app):
        path = "/v0/spaces/s1/dispatches"
        guess = await helpers.request(app, "GET", path, headers={"authorization": "Bearer dev"})
        mine = await helpers.request(app, "GET", path, headers={"authorization": f"Bearer {owner}"})
    assert (guess.status, mine.status) == (401, 200)


def test_build_rejects_an_unknown_auth_mode(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="auth"):
        build("fake", sandbox_root=tmp_path, auth="open")


def test_strict_auth_over_the_in_memory_fake_profile_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("PPMA_OWNER_TOKEN", "owner-secret-0123456789abcdefghijklmnop")
    with caplog.at_level("WARNING", logger="ppma.bootstrap"):
        build("fake", sandbox_root=tmp_path, auth="strict")
    assert any("app tokens" in record.getMessage() for record in caplog.records)
