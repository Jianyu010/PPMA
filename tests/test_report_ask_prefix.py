"""Offline regression for the ask-prefix report: no model calls, no prompt text out (#783)."""

import asyncio

from ppma.hyper_agent.ports import ContextBlock, HistoryMessage, JsonShape
from ppma.hyper_agent.ports.ask import AskRequest
from scripts.report_ask_prefix import (
    SEPARATOR,
    capture,
    compare,
    medians,
    report,
    wire_text,
)

FAST = {"stall_seconds": 5.0, "phase_timeout": 60.0, "drain_timeout": 30.0}


def test_wire_text_is_instructions_then_history_then_body() -> None:
    request = AskRequest(
        task="ingest.gate",
        instructions="sys",
        question="q",
        shape=JsonShape({"type": "object"}),
        history=(HistoryMessage(role="user", text="earlier"),),
        context=(ContextBlock(label="NOW", content='{"at": "2026-10-22"}'),),
    )
    parts = wire_text(request).split(SEPARATOR)
    assert parts[0] == "sys"
    assert parts[1] == "earlier"
    assert "### NOW" in parts[2]
    assert "### QUESTION\nq" in parts[2]


def test_report_measures_same_task_prefix_separately_from_any_earlier_ask() -> None:
    result = report(
        [
            ("first", "SYS:common A-body"),  # no earlier ask: nothing to reuse
            ("second", "SYS:common B-body"),  # another task shares only the preamble
            ("first", "SYS:common A-body2"),  # same task: the whole first ask is a prefix
        ]
    )
    first = result["tasks"]["first"]
    assert first["asks"] == 2
    assert first["repeat_asks"] == 1
    assert first["same_task_ratios"] == [None, 0.9444]
    assert first["repeat_ratio"] == 0.9444
    assert first["same_task_ratio"] == 0.4857
    assert first["any_prefix_ratio"] == 0.4857
    second = result["tasks"]["second"]
    assert second["repeat_asks"] == 0
    assert second["repeat_ratio"] is None
    assert second["any_prefix_ratio"] == 0.6471
    assert result["totals"] == {
        "asks": 3,
        "wire_chars": 52,
        "repeat_asks": 1,
        "repeat_ratio": 0.9444,
        "same_task_ratio": 0.3269,
        "any_prefix_ratio": 0.5385,
    }


def test_report_keeps_no_prompt_text() -> None:
    result = report([("ingest.gate", "a secret event body"), ("ingest.extract", "another body")])
    assert "secret" not in str(result)
    assert "body" not in str(result)


def test_medians_skip_a_run_that_never_repeated_the_task_but_say_how_many_they_used() -> None:
    before = report([("ingest.gate", "aaaa"), ("ingest.gate", "xxbb")])
    after = report([("ingest.gate", "aaaa"), ("ingest.gate", "aabb")])
    short = report([("ingest.gate", "aaaa")])
    assert medians([before, after])["totals"] == {
        "repeat_ratio": 0.25,
        "runs": 2,
        "runs_repeated": 2,
    }
    assert medians([after, short]) == {
        "tasks": {"ingest.gate": {"repeat_ratio": 0.5, "runs_asked": 2, "runs_repeated": 1}},
        "totals": {"repeat_ratio": 0.5, "runs": 2, "runs_repeated": 1},
    }
    assert medians([short]) == {
        "tasks": {"ingest.gate": {"repeat_ratio": None, "runs_asked": 1, "runs_repeated": 0}},
        "totals": {"repeat_ratio": None, "runs": 1, "runs_repeated": 0},
    }


def test_compare_reports_the_delta_and_how_many_nights_each_side_used() -> None:
    before = medians([report([("ingest.gate", "aaaa"), ("ingest.gate", "xxbb")])])
    after = medians([report([("ingest.gate", "aaaa"), ("ingest.gate", "aabb")])])
    compared = compare(before, after)
    assert compared["tasks"]["ingest.gate"] == {
        "before_ratio": 0.0,
        "after_ratio": 0.5,
        "delta": 0.5,
        "before_nights": 1,
        "after_nights": 1,
        "before_nights_asked": 1,
        "after_nights_asked": 1,
    }
    assert compared["totals"]["delta"] == 0.5
    assert compared["totals"]["after_nights"] == 1
    assert compared["totals"]["after_nights_asked"] == 1


def test_compare_reads_the_asked_count_of_a_report_written_before_it_was_reported() -> None:
    # A report from an earlier revision has the ratios but not `runs_repeated`: keep the exact
    # count null and report the asked count separately, so a bound is never read as exact.
    legacy = {
        "median": {
            "tasks": {"ingest.gate": {"repeat_ratio": 0.1, "runs_asked": 2}},
            "totals": {"repeat_ratio": 0.1, "runs": 2},
        }
    }
    current = medians([report([("ingest.gate", "aaaa"), ("ingest.gate", "aabb")])])
    compared = compare(legacy, current)
    assert compared["tasks"]["ingest.gate"]["before_nights"] is None
    assert compared["tasks"]["ingest.gate"]["before_nights_asked"] == 2
    assert compared["tasks"]["ingest.gate"]["after_nights"] == 1
    assert compared["totals"]["before_nights"] is None
    assert compared["totals"]["before_nights_asked"] == 2
    assert compared["totals"]["after_nights"] == 1


def test_a_captured_night_reports_every_task_without_calling_a_model() -> None:
    asks = asyncio.run(capture(**FAST))
    assert asks  # the night asks something
    result = report(asks)
    # Only what the night guarantees: the counts follow its asks, and no task lacks a first ask.
    assert result["totals"]["asks"] == len(asks)
    assert set(result["tasks"]) == {task for task, _ in asks}
    assert result["totals"]["repeat_asks"] == sum(
        row["repeat_asks"] for row in result["tasks"].values()
    )
    assert result["totals"]["repeat_asks"] < len(asks)
