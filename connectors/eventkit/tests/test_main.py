"""The command line refuses flag combinations that cannot do what they say."""

import sys

import pytest

from ppma_eventkit import main


def test_check_with_fake_is_an_error_not_a_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["ppma-eventkit", "--check", "--fake"])
    with pytest.raises(SystemExit) as stopped:
        main.main()
    assert stopped.value.code == 2
