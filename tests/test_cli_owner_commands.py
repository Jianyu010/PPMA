"""``ppma deliveries`` and ``ppma promote``: the owner routes from the command line (#2229).

The real app is served on a loopback port and the command runs in-process against it, with the
owner token in ``PPMA_OWNER_TOKEN``, so no test reads or writes this machine's ``~/.config``.
The command is synchronous by design and the server has a thread and a loop of its own, so a
test awaits its seeding and then calls it directly.
"""

import json
import socket
from pathlib import Path

import pytest

import ppma.cli as cli
from ppma.api.auth import StrictAuth
from ppma.core.delivery import PromotionState
from tests.api import delivery_kit, helpers

_PENDING = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A4"
_UNKNOWN = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A9"
_TOKEN = "t" * 32
_OWNER = "o" * 40


@pytest.fixture(autouse=True)
def _owner_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner token in the environment: never this machine's setup-token file."""
    monkeypatch.setenv("PPMA_OWNER_TOKEN", _TOKEN)


@pytest.mark.anyio
async def test_the_listing_marks_what_waits_for_activation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with delivery_kit.serving(tmp_path) as (base, state, _target):
        await delivery_kit.seed(
            state, delivery_kit.delivered(_PENDING, promotion=PromotionState.PENDING)
        )
        code = cli.main(["deliveries", "--server", base])

    out = capsys.readouterr()
    assert code == 0
    assert out.err == ""
    lines = out.out.splitlines()
    assert lines[0].split() == ["DELIVERY", "ID", "STATUS", "TARGET", "TITLE"]
    assert _PENDING in lines[1]
    assert "pending" in lines[1]
    assert "github://owner/repo" in lines[1]
    assert "Fix the lock" in lines[1]
    assert lines[2] == "1 of these wait for activation: ppma promote <delivery id>."


@pytest.mark.anyio
async def test_an_empty_listing_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with delivery_kit.serving(tmp_path) as (base, _state, _target):
        code = cli.main(["deliveries", "--server", base])

    assert code == 0
    assert capsys.readouterr().out == "No deliveries in space 'me'.\n"


@pytest.mark.anyio
async def test_promote_activates_the_publication_and_prints_where_it_is(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with delivery_kit.serving(tmp_path) as (base, state, target):
        await delivery_kit.seed(
            state, delivery_kit.delivered(_PENDING, promotion=PromotionState.PENDING)
        )
        code = cli.main(["promote", _PENDING, "--server", base])

    out = capsys.readouterr()
    assert code == 0
    assert out.err == ""
    assert out.out == (
        f"Activated {_PENDING}: {delivery_kit.URL} is now active (published as draft).\n"
    )
    assert len(target.promotions) == 1


@pytest.mark.anyio
async def test_json_prints_records_and_nothing_else(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with delivery_kit.serving(tmp_path) as (base, state, _target):
        await delivery_kit.seed(
            state, delivery_kit.delivered(_PENDING, promotion=PromotionState.PENDING)
        )
        assert cli.main(["deliveries", "--json", "--server", base]) == 0
        listed = capsys.readouterr()
        assert cli.main(["promote", _PENDING, "--json", "--server", base]) == 0
        promoted = capsys.readouterr()

    assert [record["delivery_id"] for record in map(json.loads, listed.out.splitlines())] == [
        _PENDING
    ]
    record = json.loads(promoted.out)
    assert record["promotion"] == "promoted"
    assert record["promotion_url"] == delivery_kit.URL
    assert promoted.err == ""


@pytest.mark.anyio
async def test_a_refused_activation_exits_one_with_the_servers_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with delivery_kit.serving(tmp_path) as (base, _state, _target):
        code = cli.main(["promote", _UNKNOWN, "--server", base])

    out = capsys.readouterr()
    assert code == 1
    assert out.out == ""
    assert out.err.startswith("ppma promote: no delivery")


@pytest.mark.anyio
async def test_a_target_that_refuses_exits_one_with_its_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = delivery_kit.DraftTarget(refusal="still a draft upstream")
    with delivery_kit.serving(tmp_path, target=target) as (base, state, _target):
        await delivery_kit.seed(
            state, delivery_kit.delivered(_PENDING, promotion=PromotionState.PENDING)
        )
        code = cli.main(["promote", _PENDING, "--server", base])

    out = capsys.readouterr()
    assert code == 1
    assert out.out == ""
    assert f"ppma promote: {_PENDING} is not active: still a draft upstream" in out.err


def test_no_server_says_how_to_start_one(capsys: pytest.CaptureFixture[str]) -> None:
    with helpers.unserved() as base:
        code = cli.main(["deliveries", "--server", base, "--timeout", "5"])

    out = capsys.readouterr()
    assert code == 1
    assert f"no PPMA server answered at {base}" in out.err
    assert "`ppma serve`" in out.err


def test_a_slow_server_is_not_reported_as_an_absent_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A listening socket that never answers: the client times out, and the owner is told to wait,
    # not to start a server that is already running (#2231 F2).
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        base = f"http://127.0.0.1:{held.getsockname()[1]}"
        code = cli.main(["deliveries", "--server", base, "--timeout", "0.5"])

    out = capsys.readouterr()
    assert code == 1
    assert "did not answer" in out.err
    assert "`ppma serve`" not in out.err


@pytest.mark.anyio
async def test_a_rejected_owner_token_says_which_token_to_fix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with delivery_kit.serving(tmp_path, auth=StrictAuth(_OWNER)) as (base, _state, _target):
        code = cli.main(["deliveries", "--server", base])

    out = capsys.readouterr()
    assert code == 1
    assert "rejected the owner token" in out.err
    assert "setup-token" in out.err


def test_an_unusable_wall_limit_is_one_line(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["promote", _PENDING, "--timeout", "0"]) == 1
    assert "positive number of seconds" in capsys.readouterr().err


def test_a_title_stays_on_one_row() -> None:
    assert cli._one_line("Fix\nthe   lock") == "Fix the lock"
    cut = cli._one_line("x" * 100)
    assert len(cut) == 60
    assert cut.endswith("…")


def test_a_title_cannot_drive_the_terminal() -> None:
    # A title is whatever a remote system or a model wrote; an escape sequence printed verbatim
    # can clear the screen, hide the rows, or open the clipboard (#2231 F3).
    hostile = "\x1b[2J\x1b]52;c;aGFjaw==\x07Fix\x00 the\x85 lock​"
    assert cli._one_line(hostile) == "[2J ]52;c;aGFjaw== Fix the lock"
