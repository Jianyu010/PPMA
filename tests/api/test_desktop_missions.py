"""Desktop launches preserve explicit owner approvals for code missions."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

DESKTOP = Path(__file__).resolve().parents[2] / "desktop"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _node(body: str) -> object:
    result = subprocess.run(
        ["node", "--input-type=commonjs"],
        input=f"const {{ missionEnv }} = require({json.dumps(str(DESKTOP / 'missions.js'))});\n"
        + body,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_ordinary_launch_passes_approved_repo_and_execution_to_backend(tmp_path: Path) -> None:
    config = json.dumps({"mission_repos": {"Owner/Repo": str(tmp_path)}, "mission_code": True})
    assert _node(f"console.log(JSON.stringify(missionEnv({config}, {{}})));") == {
        "PPMA_MISSION_REPOS": json.dumps(
            {"Owner/Repo": str(tmp_path)}, separators=(",", ":"), ensure_ascii=False
        ),
        "PPMA_MISSION_CODE": "on",
    }


def test_environment_override_can_disable_saved_code_execution(tmp_path: Path) -> None:
    config = json.dumps({"mission_repos": {"owner/repo": str(tmp_path)}, "mission_code": True})
    env = {"PPMA_MISSION_CODE": "off", "PPMA_MISSION_REPOS": "{}", "PPMA_AGENT_SANDBOX": "off"}
    assert _node(f"console.log(JSON.stringify(missionEnv({config}, {json.dumps(env)})));") == env


def test_defaults_approve_nothing_and_do_not_change_isolation() -> None:
    assert _node("console.log(JSON.stringify(missionEnv({}, {PATH: 'existing'})));") == {
        "PATH": "existing"
    }
    assert _node("console.log(JSON.stringify(missionEnv({mission_code: false}, {})));") == {
        "PPMA_MISSION_CODE": "off"
    }


def test_a_saved_mission_budget_reaches_the_backend() -> None:
    """#2239: the wall clock is a desktop setting, and an explicit variable still outranks it."""
    assert _node("console.log(JSON.stringify(missionEnv({mission_seconds: 1200}, {})));") == {
        "PPMA_MISSION_SECONDS": "1200"
    }
    assert _node(
        "console.log(JSON.stringify(missionEnv({mission_seconds: 1200}, "
        "{PPMA_MISSION_SECONDS: '900'})));"
    ) == {"PPMA_MISSION_SECONDS": "900"}


def test_a_blank_environment_value_falls_through_to_the_saved_budget() -> None:
    """Review F1: a blank variable is unset, exactly as the backend reads it."""
    assert _node(
        "console.log(JSON.stringify(missionEnv({mission_seconds: 1200}, "
        "{PPMA_MISSION_SECONDS: ''})));"
    ) == {"PPMA_MISSION_SECONDS": "1200"}
    assert _node(
        "console.log(JSON.stringify(missionEnv({mission_seconds: 1200}, "
        "{PPMA_MISSION_SECONDS: '  '})));"
    ) == {"PPMA_MISSION_SECONDS": "1200"}
    seen = _node(
        "Object.defineProperty(process, 'platform', {value:'win32'}); "
        "console.log(JSON.stringify(missionEnv({mission_seconds: 1200}, "
        "{ppma_mission_seconds:' '})));"
    )
    assert seen == {"PPMA_MISSION_SECONDS": "1200"}


def test_a_blank_variable_of_any_spelling_leaves_the_child_environment() -> None:
    """Review F4: on Windows `process.env` finds any spelling; the copy is cleaned by spelling."""
    insensitive = (
        "const insensitive = (source) => new Proxy(source, {get(target, property) {"
        "if (typeof property !== 'string' || Reflect.has(target, property)) "
        "return Reflect.get(target, property);"
        "const found = Object.keys(target).find("
        "(name) => name.toUpperCase() === property.toUpperCase());"
        "return found === undefined ? undefined : Reflect.get(target, found);}});"
    )
    seen = _node(
        insensitive + " Object.defineProperty(process, 'platform', {value:'win32'}); "
        "console.log(JSON.stringify(missionEnv({mission_code: true, mission_seconds: 900}, "
        "insensitive({ppma_mission_code: '', ppma_mission_seconds: ' '}))));"
    )
    assert seen == {"PPMA_MISSION_CODE": "on", "PPMA_MISSION_SECONDS": "900"}


def test_a_blank_variable_is_stripped_without_a_saved_setting_too() -> None:
    """Review F4: a blank `PPMA_MISSION_CODE` the desktop leaves alone makes the backend refuse."""
    assert _node(
        "console.log(JSON.stringify(missionEnv({}, {PPMA_MISSION_CODE: '', PATH: 'existing'})));"
    ) == {"PATH": "existing"}


def test_a_blank_code_override_falls_through_to_the_saved_setting() -> None:
    """Review F3: the blank rule is not the wall clock's own — every mission setting reads it."""
    assert _node(
        "console.log(JSON.stringify(missionEnv({mission_code: true}, {PPMA_MISSION_CODE: ''})));"
    ) == {"PPMA_MISSION_CODE": "on"}
    assert _node(
        "Object.defineProperty(process, 'platform', {value:'win32'}); "
        "console.log(JSON.stringify(missionEnv({mission_code: false}, "
        "{ppma_mission_code:'  '})));"
    ) == {"PPMA_MISSION_CODE": "off"}


def test_a_blank_repository_override_falls_through_to_the_saved_approvals(
    tmp_path: Path,
) -> None:
    """Review F3: a blank `PPMA_MISSION_REPOS` is no approval, so the saved one must apply."""
    config = json.dumps({"mission_repos": {"owner/repo": str(tmp_path)}})
    assert _node(
        f"console.log(JSON.stringify(missionEnv({config}, {{PPMA_MISSION_REPOS: ' '}})));"
    ) == {
        "PPMA_MISSION_REPOS": json.dumps(
            {"owner/repo": str(tmp_path)}, separators=(",", ":"), ensure_ascii=False
        )
    }


@pytest.mark.parametrize(
    "config",
    [
        {"mission_code": "on"},
        {"mission_code": None},
        {"mission_repos": []},
        {"mission_repos": None},
        {"mission_repos": {"not-a-repo": "/absolute"}},
        {"mission_repos": {"owner/repo": "relative"}},
        {"mission_repos": {"owner/repo": 42}},
        {"mission_seconds": 0},
        {"mission_seconds": -5},
        {"mission_seconds": "1200"},
        {"mission_seconds": 1.5},
        {"mission_seconds": None},
    ],
)
def test_invalid_approval_is_an_error_not_silent_fallback(config: object) -> None:
    seen = _node(
        f"try {{ missionEnv({json.dumps(config)}, {{}}); console.log('false'); }} "
        "catch (e) { console.log(JSON.stringify(e.message)); }"
    )
    assert isinstance(seen, str)
    assert "mission_" in seen


def test_saved_config_is_ignored_when_environment_explicitly_overrides_it() -> None:
    assert _node(
        "console.log(JSON.stringify(missionEnv("
        "{mission_code: 'invalid', mission_repos: null}, "
        "{PPMA_MISSION_CODE: 'off', PPMA_MISSION_REPOS: '{}'})));"
    ) == {"PPMA_MISSION_CODE": "off", "PPMA_MISSION_REPOS": "{}"}


def test_mission_environment_does_not_mutate_input() -> None:
    assert _node(
        "const env = Object.freeze({PATH:'existing'}); "
        "const config = Object.freeze({mission_code:true}); "
        "missionEnv(config, env); console.log(JSON.stringify(env));"
    ) == {"PATH": "existing"}


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_environment_override_respects_platform_case_rules(platform: str) -> None:
    seen = _node(
        f"Object.defineProperty(process, 'platform', {{value: {json.dumps(platform)}}}); "
        "console.log(JSON.stringify(missionEnv({mission_code: true, mission_repos: null}, "
        "{ppma_mission_code: 'off', ppma_mission_repos: '{}', "
        "PPMA_MISSION_REPOS: '{}'})));"
    )
    assert isinstance(seen, dict)
    if platform == "win32":
        assert "PPMA_MISSION_CODE" not in seen
    else:
        assert seen["PPMA_MISSION_CODE"] == "on"
    assert seen["ppma_mission_code"] == "off"


def test_windows_lowercase_repo_override_bypasses_invalid_saved_mapping() -> None:
    seen = _node(
        "Object.defineProperty(process, 'platform', {value:'win32'}); "
        "console.log(JSON.stringify(missionEnv({mission_repos:null}, "
        "{ppma_mission_repos:'{}'})));"
    )
    assert seen == {"ppma_mission_repos": "{}"}
