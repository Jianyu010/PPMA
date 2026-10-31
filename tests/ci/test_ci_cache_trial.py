"""The cold/warm cache trial: its call plan, its gates and its report (#1959 scope 3).

Offline only: a fake transport stands in for the engine, so the suite proves what the script
would send, that it refuses an unauthorized or oversized run before the first call, and that
the report keeps counts rather than prompts.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_cache_trial
from scripts.ci_cache_trial import (
    AUTHORIZATION,
    SHAPES,
    Record,
    Send,
    Usage,
    attribution,
    plan,
    refusals,
    report,
)


class FakeTransport:
    """Answers with fixed counts and records what it was asked, like an engine would."""

    def __init__(self, *, cache_read: int | None = 0, input_tokens: int = 2048) -> None:
        self.cache_read = cache_read
        self.input_tokens = input_tokens
        self.sent: list[Sequence[dict[str, str]]] = []

    def send(self, messages: Sequence[dict[str, str]]) -> Usage:
        self.sent.append(messages)
        return Usage(
            input_tokens=self.input_tokens,
            output_tokens=1,
            cache_read_tokens=self.cache_read,
            seconds=0.5,
        )


RUN = "0f1e2d3c4b5a6978"


def _plan(
    trials: int = 3, sends: int = 3, prefix_tokens: int = 2048, run_id: str | None = RUN
) -> list[Send]:
    return plan(trials=trials, sends=sends, prefix_tokens=prefix_tokens, run_id=run_id)


def _records(
    sends: Sequence[Send], *, cold: int | None, identical: int | None, append: int | None
) -> list[Record]:
    """One record per send, with the cache read that shape's name implies."""
    reads = {"cold": cold, "warm-identical": identical, "warm-append": append}
    return [
        Record(
            send=send,
            usage=Usage(
                input_tokens=2048,
                output_tokens=1,
                cache_read_tokens=reads[send.shape],
                seconds=0.5,
            ),
        )
        for send in sends
    ]


def _document(
    cold: int | None = 0, identical: int | None = 2048, append: int | None = 1024
) -> dict[str, Any]:
    return report(
        _records(_plan(), cold=cold, identical=identical, append=append),
        model="fake",
        run_id=RUN,
        trials=3,
        sends=3,
        prefix_tokens=2048,
        planned_calls=21,
    )


def test_three_shapes_with_three_independent_trials_each() -> None:
    planned = _plan()
    counts = {shape: sum(1 for send in planned if send.shape == shape) for shape in SHAPES}
    assert counts == {"cold": 3, "warm-identical": 9, "warm-append": 9}
    assert len(planned) == 21


def test_every_trial_starts_its_own_prefix_so_it_is_cold() -> None:
    firsts = [send for send in _plan() if send.first]
    openings = [send.messages[0]["content"] for send in firsts]
    # One distinct opening per (shape, trial): two trials share no prefix, which is what makes
    # each of them a cold start rather than a reheated neighbour.
    assert len(set(openings)) == len(openings) == 9
    for send in firsts:
        assert send.messages[0]["content"].startswith(f"run={RUN} trial={send.shape}/{send.trial}")


def test_two_runs_do_not_share_a_prefix_because_the_cache_outlives_the_process() -> None:
    # The salt is the run's, not the trial's: a second invocation of the same shapes would
    # otherwise start warm on the first run's prompts and have no cold baseline at all (F1).
    first = [send.messages[0]["content"] for send in _plan(run_id=None)]
    second = [send.messages[0]["content"] for send in _plan(run_id=None)]
    assert first != second


def test_an_explicit_run_id_makes_the_plan_reproducible() -> None:
    assert _plan() == _plan()


def test_warm_identical_repeats_the_request_unchanged() -> None:
    for trial in range(3):
        mine = [s for s in _plan() if s.shape == "warm-identical" and s.trial == trial]
        assert len(mine) == 3
        assert all(send.messages == mine[0].messages for send in mine)


def test_warm_append_grows_the_conversation_one_line_at_a_time() -> None:
    mine = [s for s in _plan() if s.shape == "warm-append" and s.trial == 0]
    bodies = [send.messages[1]["content"] for send in mine]
    assert bodies[0] == ci_cache_trial.filler(2048)
    for number, body in enumerate(bodies[1:], start=1):
        assert body.startswith(bodies[0])
        assert body.splitlines()[-1] == f"line {number}"
        assert len(body.splitlines()) == 1 + number


def test_the_plan_is_refused_over_the_call_cap_before_any_send() -> None:
    planned = _plan()
    assert refusals(planned, 20, authorized=True) == "the plan needs 21 calls; --max-calls is 20"
    assert refusals(planned, 21, authorized=True) is None


def test_a_live_run_needs_the_literal_authorization_and_a_cap() -> None:
    planned = _plan()
    assert (
        refusals(planned, 60, authorized=False) == f"a live run needs --authorize {AUTHORIZATION}"
    )
    assert refusals(planned, 0, authorized=True) == "a live run needs --max-calls"


def test_the_cli_sends_nothing_without_its_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PPMA_CACHE_TRIAL_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("PPMA_CACHE_TRIAL_KEY", "unused")

    def refuse(*args: object, **kwargs: object) -> FakeTransport:
        message = "the CLI built a transport it should have refused"
        raise AssertionError(message)

    monkeypatch.setattr(ci_cache_trial, "HttpTransport", refuse)
    assert ci_cache_trial.main(["--max-calls", "60", "--model", "fake"]) == 2


def test_plan_mode_sends_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*args: object, **kwargs: object) -> FakeTransport:
        message = "plan mode built a transport"
        raise AssertionError(message)

    monkeypatch.setattr(ci_cache_trial, "HttpTransport", refuse)
    assert ci_cache_trial.main(["--plan"]) == 0
    assert "21 calls" in capsys.readouterr().out


class FailingTransport(FakeTransport):
    """Answers until the given call number, then fails the way a gateway does."""

    def __init__(self, *, fail_at: int, cache_read: int | None = 0) -> None:
        super().__init__(cache_read=cache_read)
        self.fail_at = fail_at

    def send(self, messages: Sequence[dict[str, str]]) -> Usage:
        if len(self.sent) == self.fail_at:
            raise ci_cache_trial.SendError("HTTP 502")
        return super().send(messages)


def test_a_failed_call_ends_the_run_and_keeps_what_it_bought() -> None:
    planned = _plan()
    transport = FailingTransport(fail_at=4)
    records, failure = ci_cache_trial.run(planned, transport)
    assert len(records) == 4
    # Nothing is retried and nothing is counted as a success: the run stops at the failure.
    assert len(transport.sent) == 4
    assert failure is not None
    stopped = planned[4]
    assert failure == f"{stopped.shape} trial {stopped.trial} send {stopped.index}: HTTP 502"
    document = report(
        records,
        model="fake",
        run_id=RUN,
        trials=3,
        sends=3,
        prefix_tokens=2048,
        planned_calls=len(planned),
        failure=failure,
    )
    # The counts already paid for survive, and the state says the run did not finish (F2).
    assert document["state"] == "PARTIAL"
    assert document["spent_calls"] == 4
    assert document["failure"] == failure


def test_the_cli_writes_a_partial_report_and_exits_nonzero_on_a_failed_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    transport = FailingTransport(fail_at=2)
    monkeypatch.setenv("PPMA_CACHE_TRIAL_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("PPMA_CACHE_TRIAL_KEY", "unused")
    monkeypatch.setattr(ci_cache_trial, "HttpTransport", lambda *a, **k: transport)
    out = tmp_path / "trial.json"
    code = ci_cache_trial.main(
        ["--authorize", AUTHORIZATION, "--max-calls", "60", "--model", "fake", "--out", str(out)]
    )
    assert code == 1
    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["state"] == "PARTIAL"
    assert document["spent_calls"] == 2
    assert "HTTP 502" in document["failure"]


def test_the_cli_runs_an_authorized_plan_and_writes_its_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The whole path, with the engine replaced: every planned call is spent once and the
    report lands on disk."""
    transport = FakeTransport(cache_read=1024)
    monkeypatch.setenv("PPMA_CACHE_TRIAL_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("PPMA_CACHE_TRIAL_KEY", "unused")
    monkeypatch.setattr(ci_cache_trial, "HttpTransport", lambda *a, **k: transport)
    out = tmp_path / "trial.json"
    code = ci_cache_trial.main(
        ["--authorize", AUTHORIZATION, "--max-calls", "60", "--model", "fake", "--out", str(out)]
    )
    assert code == 0
    assert len(transport.sent) == 21
    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["spent_calls"] == 21
    assert document["model"] == "fake"
    assert document["state"] == "COMPLETE"


def test_the_report_splits_first_sends_from_the_ones_that_could_reuse() -> None:
    document = _document()
    shapes = document["shapes"]
    identical = shapes["warm-identical"]
    assert identical["sends"] == 9
    assert identical["first_sends"]["sends"] == 3
    assert identical["later_sends"]["sends"] == 6
    assert identical["first_sends"]["cache_hit_ratio"] == 1.0
    assert identical["later_sends"]["cache_hit_ratio"] == 1.0
    # The cold shape has no later sends, and an empty group is not a measured zero either.
    assert shapes["cold"]["later_sends"]["sends"] == 0
    assert shapes["cold"]["later_sends"]["cache_read_tokens"] is None
    assert document["spent_calls"] == 21
    assert document["state"] == "COMPLETE"


def test_an_unreported_cache_field_is_unknown_not_zero() -> None:
    document = _document(cold=None, identical=None, append=None)
    for shape in SHAPES:
        row = document["shapes"][shape]
        assert row["cache_read_tokens"] is None
        assert row["cache_hit_ratio"] is None
        assert row["cache_read_reported_sends"] == 0
    assert document["attribution"].startswith("UNATTRIBUTED")


def test_repeats_that_do_not_reuse_stay_unattributed() -> None:
    shapes = {
        "cold": {"cache_hit_ratio": 0.0},
        "warm-identical": {"cache_hit_ratio": 0.0},
        "warm-append": {"cache_hit_ratio": 0.0},
    }
    assert attribution(shapes) == "UNATTRIBUTED: repeats did not reuse more than the cold baseline"


def test_an_identical_repeat_that_reuses_is_attributed_to_it() -> None:
    shapes = {
        "cold": {"cache_hit_ratio": 0.0},
        "warm-identical": {"cache_hit_ratio": 0.9},
        "warm-append": {"cache_hit_ratio": 0.5},
    }
    assert attribution(shapes) == "prefix reuse on an identical repeat"


def test_the_report_carries_no_prompt_text() -> None:
    text = json.dumps(_document())
    assert "registry keeps a short ledger" not in text
    assert "trial=warm-identical/0" not in text
    assert "Reply with the word OK" not in text
