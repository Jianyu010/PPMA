"""``bootstrap.build`` and the ``ppma serve`` flags: validation, defaults, the calibration file."""

import asyncio
import json
import logging
import re
from pathlib import Path

import pytest

from ppma.bootstrap import build, build_llm_client, load_calibration
from ppma.cli import main
from ppma.core.calibration import Learning
from ppma.core.decisions import CommandDraft
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore
from ppma.hyper_agent.ports import AskRequest, TextShape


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
        build("default", data_dir=tmp_path, agent="openai")


def test_build_replay_does_not_require_a_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PPMA_LLM_BASE_URL", raising=False)
    (tmp_path / "take.json").write_text('{"version": 1, "records": []}', encoding="utf-8")
    app = build(
        "default",
        data_dir=tmp_path / "data",
        agent="openai",
        inference="replay",
        cassette=tmp_path / "take.json",
    )
    assert app is not None


def test_build_replay_requires_a_cassette(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cassette"):
        build("default", data_dir=tmp_path, inference="replay")


def test_build_record_on_the_fake_profile_requires_a_cassette() -> None:
    with pytest.raises(ValueError, match="cassette"):
        build("fake", inference="record")


def test_build_record_defaults_into_the_data_dirs_cassettes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / ".git").mkdir()  # the data dir's own default is never refused (#463)
    data = tmp_path / "data"
    with caplog.at_level(logging.INFO, logger="ppma.bootstrap"):
        build("default", data_dir=data, inference="record")
    cassettes = data / "cassettes"
    assert cassettes.is_dir()
    assert cassettes.stat().st_mode & 0o777 == 0o700
    line = next(message for message in caplog.messages if message.startswith("inference:"))
    recorded = Path(line.split("cassette=")[1].split()[0])
    assert recorded.parent == cassettes
    assert re.fullmatch(r"\d{8}T\d{12}Z\.json", recorded.name), recorded.name


def test_build_record_refuses_a_cassette_inside_a_git_work_tree(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    with pytest.raises(ValueError, match="git work tree"):
        build("fake", inference="record", cassette=tmp_path / ".ppma" / "take.json")
    assert not (tmp_path / ".ppma").exists(), "nothing is written before the refusal"


def test_build_record_finds_a_linked_worktree_by_its_git_file(tmp_path: Path) -> None:
    (tmp_path / ".git").write_text("gitdir: /elsewhere/.git/worktrees/x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="git work tree"):
        build("fake", inference="record", cassette=tmp_path / "take.json")


def test_build_record_sees_through_a_symlink_out_of_a_git_work_tree(tmp_path: Path) -> None:
    repo, outside = tmp_path / "repo", tmp_path / "outside"
    (repo / ".git").mkdir(parents=True)
    outside.mkdir()
    (repo / "take.json").symlink_to(outside / "take.json")
    with pytest.raises(ValueError, match="git work tree"):
        build("fake", inference="record", cassette=repo / "take.json")


def test_build_record_synthetic_may_record_inside_a_git_work_tree(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    cassette = tmp_path / "soak" / "night.json"
    build("fake", agent_instance=FakeAgent(), inference="record", cassette=cassette, synthetic=True)
    _cassette_with_one_record(cassette, synthetic=True)
    assert json.loads(cassette.read_text(encoding="utf-8"))["synthetic"] is True
    assert CassetteStore.open(cassette, mode="replay").synthetic


def test_build_replay_from_inside_a_git_work_tree_is_unchanged(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    cassette = _cassette_with_one_record(tmp_path / "take.json")
    assert build("fake", inference="replay", cassette=cassette) is not None


def _cassette_with_one_record(path: Path, *, synthetic: bool = False) -> Path:
    request = AskRequest(task="t", instructions="i", question="q", shape=TextShape())
    store = CassetteStore.open(path, mode="record", synthetic=synthetic)
    asyncio.run(ReplayAgent(store, FakeAgent()).ask(request))
    return path


def test_build_record_refuses_a_cassette_that_already_holds_records(tmp_path: Path) -> None:
    cassette = _cassette_with_one_record(tmp_path / "take.json")
    with pytest.raises(ValueError, match="already holds 1 records"):
        build("fake", inference="record", cassette=cassette)
    app = build(
        "fake",
        inference="record",
        cassette=cassette,
        cassette_reuse=True,
    )
    assert app is not None


def test_build_record_into_a_new_or_empty_cassette_is_fine(tmp_path: Path) -> None:
    (tmp_path / "empty.json").write_text('{"version": 1, "records": []}', encoding="utf-8")
    for name in ("new.json", "empty.json"):
        build("fake", inference="record", cassette=tmp_path / name)


def test_build_replay_refuses_a_missing_cassette(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not exist"):
        build("fake", inference="replay", cassette=tmp_path / "no.json")


def test_build_logs_the_inference_mode_and_record_count(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cassette = _cassette_with_one_record(tmp_path / "take.json")
    with caplog.at_level(logging.INFO, logger="ppma.bootstrap"):
        build("fake", inference="replay", cassette=cassette)
    line = next(message for message in caplog.messages if message.startswith("inference:"))
    assert "mode=replay" in line
    assert "records=1" in line
    assert str(cassette) in line


def test_build_rejects_unknown_inference_agent_and_profile(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="inference"):
        build("default", data_dir=tmp_path, inference="builtin")
    with pytest.raises(ValueError, match="agent"):
        build("fake", agent="legacy")
    with pytest.raises(ValueError, match="profile"):
        build("nope", data_dir=tmp_path)
    with pytest.raises(ValueError, match="profile"):
        build("demo", data_dir=tmp_path)
    with pytest.raises(ValueError, match="data_dir"):
        build("fake", data_dir=tmp_path)


# ----------------------------------------------------------------- CLI


@pytest.mark.parametrize(
    "argv",
    [
        ["--inference", "replay"],
        ["--profile", "fake", "--inference", "record"],
        ["--synthetic"],
        ["--inference", "replay", "--cassette", "x.json", "--synthetic"],
    ],
)
def test_cli_rejects_a_cassette_flag_out_of_place(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as info:
        main(["serve", *argv])
    assert info.value.code == 2


def test_cli_record_passes_synthetic_and_no_cassette_to_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, object] = {}

    def fake_build(profile: str, **kwargs: object) -> object:
        seen.update(kwargs)
        return object()

    monkeypatch.setattr("ppma.cli.build", fake_build)
    monkeypatch.setattr("ppma.cli._run_server", lambda *args, **kwargs: None)
    main(["serve", "--data-dir", str(tmp_path), "--inference", "record", "--synthetic"])
    assert seen["cassette"] is None
    assert seen["synthetic"] is True


def test_cli_passes_the_agent_timeout_to_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, object] = {}

    def fake_build(profile: str, **kwargs: object) -> object:
        seen.update(kwargs)
        return object()

    monkeypatch.setattr("ppma.cli.build", fake_build)
    monkeypatch.setattr("ppma.cli._run_server", lambda *args, **kwargs: None)
    main(["serve", "--data-dir", str(tmp_path), "--agent-timeout", "600"])
    assert seen["agent_timeout"] == 600.0


def test_build_refuses_a_fake_script_outside_the_fake_profiles_fake_agent(tmp_path: Path) -> None:
    """Only the fake profile's fake agent is scripted (#1293): a real engine answers from the
    model, a handed-in agent is the caller's own, and replay asks no engine at all."""
    script = {"command.decide": {"review": "nothing to do", "commands": []}}
    with pytest.raises(ValueError, match="fake profile"):
        build("default", data_dir=tmp_path, fake_script=script)
    with pytest.raises(ValueError, match="fake profile"):
        build("fake", agent="claude-code", fake_script=script)
    with pytest.raises(ValueError, match="fake profile"):
        build("fake", agent_instance=FakeAgent(), fake_script=script)
    cassette = _cassette_with_one_record(tmp_path / "take.json")
    with pytest.raises(ValueError, match="replay"):
        build("fake", inference="replay", cassette=cassette, fake_script=script)


def test_cli_passes_the_fake_script_to_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script = tmp_path / "fake-script.json"
    script.write_text('{"command.decide": {"review": "nothing to do", "commands": []}}', "utf-8")
    seen: dict[str, object] = {}

    def fake_build(profile: str, **kwargs: object) -> object:
        seen.update(kwargs)
        return object()

    monkeypatch.setattr("ppma.cli.build", fake_build)
    monkeypatch.setattr("ppma.cli._run_server", lambda *args, **kwargs: None)
    main(["serve", "--profile", "fake", "--fake-script", str(script)])
    assert seen["fake_script"] == {"command.decide": {"review": "nothing to do", "commands": []}}


@pytest.mark.parametrize(
    "argv",
    [
        ["--fake-script", "script.json"],
        ["--profile", "fake", "--agent", "claude-code", "--fake-script", "script.json"],
        [
            "--profile",
            "fake",
            "--inference",
            "replay",
            "--cassette",
            "take.json",
            "--fake-script",
            "script.json",
        ],
    ],
)
def test_cli_rejects_a_fake_script_out_of_place(argv: list[str], tmp_path: Path) -> None:
    script = tmp_path / "script.json"
    script.write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit) as info:
        main(["serve", *(str(tmp_path / a) if a == "script.json" else a for a in argv)])
    assert info.value.code == 2


@pytest.mark.parametrize("content", ["not json", "[]", '{"": {}}'])
def test_cli_rejects_a_fake_script_that_is_not_a_task_object(content: str, tmp_path: Path) -> None:
    script = tmp_path / "script.json"
    script.write_text(content, encoding="utf-8")
    with pytest.raises(SystemExit) as info:
        main(["serve", "--profile", "fake", "--fake-script", str(script)])
    assert info.value.code == 2


def test_cli_rejects_a_missing_fake_script(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as info:
        main(["serve", "--profile", "fake", "--fake-script", str(tmp_path / "absent.json")])
    assert info.value.code == 2


def test_build_refuses_a_non_positive_agent_timeout() -> None:
    with pytest.raises(ValueError, match="agent_timeout"):
        build("fake", agent_timeout=0)


@pytest.mark.parametrize("value", [float("inf"), float("nan"), -1.0])
def test_build_refuses_an_unbounded_agent_timeout(value: float) -> None:
    """An infinite ask never expires, and its transport timeout overflows the socket (#564)."""
    with pytest.raises(ValueError, match="positive, finite"):
        build("fake", agent_timeout=value)


def test_cli_refuses_an_unbounded_agent_timeout() -> None:
    with pytest.raises(SystemExit):
        main(["serve", "--agent-timeout", "1e999"])


def test_the_llm_client_timeout_covers_a_longer_ask_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 600 s ask must not be cut first by the client's own 300 s transport timeout (#564)."""
    monkeypatch.setenv("PPMA_LLM_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.delenv("PPMA_LLM_TIMEOUT", raising=False)
    assert build_llm_client(agent_timeout=600).timeout == 600
    assert build_llm_client().timeout == 300


def test_cli_cassette_reuse_needs_record(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as info:
        main(
            [
                "serve",
                "--inference",
                "replay",
                "--cassette",
                str(tmp_path / "x.json"),
                "--cassette-reuse",
            ]
        )
    assert info.value.code == 2


def test_cli_rejects_the_removed_legacy_flags() -> None:
    for argv in (
        ["serve", "--core", "legacy"],
        ["serve", "--inference", "builtin"],
        ["serve", "--inference-fixtures", "x.json"],
        ["serve", "--intake-batch-size", "3"],
        ["serve", "--profile", "demo"],
        ["serve", "--take-dir", "x"],
        ["serve", "--resume"],
        ["serve", "--settle-timeout", "5"],
        ["serve", "--demo-epoch", "2026-10-13"],
    ):
        with pytest.raises(SystemExit) as info:
            main(argv)
        assert info.value.code == 2, argv


@pytest.mark.anyio
async def test_build_wires_strict_auth_with_the_owner_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.api import helpers

    owner = "owner-secret-0123456789abcdefghijklmnop"
    monkeypatch.setenv("PPMA_OWNER_TOKEN", owner)
    app = build("fake", auth="strict")
    async with app.router.lifespan_context(app):
        path = "/v0/spaces/s1/dispatches"
        guess = await helpers.request(app, "GET", path, headers={"authorization": "Bearer dev"})
        mine = await helpers.request(app, "GET", path, headers={"authorization": f"Bearer {owner}"})
    assert (guess.status, mine.status) == (401, 200)


def test_build_rejects_an_unknown_auth_mode(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="auth"):
        build("fake", auth="open")


def test_strict_auth_over_the_in_memory_fake_profile_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("PPMA_OWNER_TOKEN", "owner-secret-0123456789abcdefghijklmnop")
    with caplog.at_level("WARNING", logger="ppma.bootstrap"):
        build("fake", auth="strict")
    assert any("app tokens" in record.getMessage() for record in caplog.records)


def test_a_handed_in_agent_records_into_and_replays_from_the_cassette(tmp_path: Path) -> None:
    import asyncio

    from ppma.hyper_agent.adapters.agents.fake import FakeAgent
    from ppma.hyper_agent.ports.ask import AskRequest, TextShape

    cassette = tmp_path / "night.json"
    request = AskRequest(task="t", instructions="i", question="q", shape=TextShape())
    recorder = build("fake", agent_instance=FakeAgent(), inference="record", cassette=cassette)
    asyncio.run(recorder.state.core._events._asks._agent.ask(request))
    assert cassette.is_file(), "a handed-in agent's answers are recorded"
    replayed = build("fake", agent_instance=FakeAgent(), inference="replay", cassette=cassette)
    # The Core's pooled agent keeps the tally under its own class-aware pool (#154).
    agent = replayed.state.core._events._asks._agent._inner
    asyncio.run(agent.ask(request))
    assert agent.snapshot()["hits"]["asks"] == 1
    assert agent.snapshot()["live"]["asks"] == 0


def test_load_calibration_reads_the_learning_table(tmp_path: Path) -> None:
    path = tmp_path / "calibration.toml"
    path.write_text(
        "default = 0.6\n"
        "[learning]\n"
        "min_labels = 25\n"
        "strength = 4\n"
        "raw_weight = 0.3\n"
        "enabled = false\n",
        encoding="utf-8",
    )
    calibrator = load_calibration(path)
    assert calibrator.calibrate(_draft("ui.notify")) == 0.6
    assert calibrator.learning == Learning(
        min_labels=25, strength=4.0, raw_weight=0.3, enabled=False
    )


@pytest.mark.parametrize(
    "table",
    [
        "min_labels = 0",
        "min_labels = 1.5",
        "strength = -1",
        "strength = inf",
        "raw_weight = -0.1",
        "raw_weight = 0.6",
        "raw_weight = 1.1",
        "enabled = 1",
        "window = 3",
    ],
)
def test_load_calibration_rejects_a_bad_learning_table(tmp_path: Path, table: str) -> None:
    path = tmp_path / "calibration.toml"
    path.write_text(f"[learning]\n{table}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="calibration"):
        load_calibration(path)
