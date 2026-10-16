"""CLI validation and wiring with both composition root and server replaced."""

from typing import Any

import pytest
import uvicorn

from ppma import cli


def test_cli_passes_server_options_without_starting_a_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel = object()
    built: dict[str, Any] = {}
    served: dict[str, Any] = {}

    def build(profile: str, **kwargs: Any) -> object:
        built.update(profile=profile, **kwargs)
        return sentinel

    def run(app: object, **kwargs: Any) -> None:
        assert app is sentinel
        served.update(kwargs)

    monkeypatch.setattr(cli, "build", build)
    monkeypatch.setattr(uvicorn, "run", run)
    assert cli.main(["serve", "--profile", "demo", "--port", "8999"]) == 0
    assert built["profile"] == "demo"
    assert served["port"] == 8999


@pytest.mark.parametrize(
    "options",
    [
        ["--settle-timeout", "0"],
        ["--intake-batch-size", "0"],
        ["--inference", "record"],
        ["--inference", "replay"],
        ["--inference", "llm", "--inference-fixtures", "fixture.json"],
    ],
)
def test_cli_rejects_invalid_settings_before_composition(
    monkeypatch: pytest.MonkeyPatch, options: list[str]
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("invalid arguments must not build the runtime")

    monkeypatch.setattr(cli, "build", forbidden)
    with pytest.raises(SystemExit) as caught:
        cli.main(["serve", *options])
    assert caught.value.code == 2
