"""Compaction at the size threshold (ADR-0041 point 6)."""

import asyncio

import pytest

from ppma.bootstrap.wiring import worker_settings
from ppma.core.workers import MessageKind, TranscriptMessage, track_key
from ppma.core.workers.compact import over_threshold
from ppma.core.workers.settings import COMPACT_FACTOR, COMPACT_FLOOR, WorkerSettings
from ppma.core.workers.stats import STATS_KEY
from tests.core.workers import helpers as h

LONG = " ".join(["finding"] * 600)


def test_a_review_past_twice_the_base_compacts_onto_a_new_base_and_the_note() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        settled = await h.review(state, "d1", h.result("d1", report=LONG), compact_floor=0)
        assert settled is not None
        assert settled.applied == ("compacted (size)",)
        after = await h.worker(state)
        (base,) = after.transcript
        assert base.kind is MessageKind.BASE
        assert LONG not in base.text, "no message before the new base remains"
        assert "Handoff note, as of change #" in base.text
        assert "they win" in base.text, "the note is dated so the base wins"
        assert after.watermark == await state.version(h.SPACE) - 1
        assert after.base_tokens == after.size
        stats = await state.get(h.SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value["compactions"] == {"size": 1}

    asyncio.run(scenario())


def test_the_threshold_is_configurable() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        settled = await h.review(state, "d1", h.result("d1", report=LONG), compact_factor=100)
        assert settled is not None
        assert settled.applied == ()
        assert len((await h.worker(state)).transcript) == 4

    asyncio.run(scenario())


def test_a_small_base_keeps_its_transcript_across_two_missions() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        await h.review(state, "d1")
        before = await h.worker(state)
        assert before.base_tokens < COMPACT_FLOOR, "a one-entry base is well under the floor"
        await h.dispatch(state, "d2")
        await h.review(state, "d2")
        after = await h.worker(state)
        assert len(after.transcript) > 1, "the second mission reused the transcript"
        stats = await state.get(h.SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value.get("compactions", {}).get("size", 0) == 0, (
            "the floor kept a small base from compacting after every mission"
        )

    asyncio.run(scenario())


def test_a_large_base_still_compacts_at_twice_its_size() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1")
        worker = (await h.worker(state)).model_copy(update={"base_tokens": 5000})
        assert not over_threshold(worker, COMPACT_FACTOR, COMPACT_FLOOR), "the floor does not bind"
        grown = worker.appended(
            TranscriptMessage(kind=MessageKind.DELTA, text="x" * (2 * 5000 * 4), sequence=1)
        )
        assert over_threshold(grown, COMPACT_FACTOR, COMPACT_FLOOR)

    asyncio.run(scenario())


def test_settings_reject_a_negative_floor() -> None:
    with pytest.raises(ValueError, match="compaction floor"):
        WorkerSettings(compact_floor=-1)
    assert WorkerSettings().compact_floor == COMPACT_FLOOR


def test_the_compact_floor_is_read_from_the_environment() -> None:
    assert worker_settings({}).compact_floor == COMPACT_FLOOR
    assert worker_settings({"PPMA_WORKERS_COMPACT_FLOOR": "500"}).compact_floor == 500
    assert worker_settings({"PPMA_WORKERS_COMPACT_FLOOR": "soon"}).compact_floor == COMPACT_FLOOR
    assert worker_settings({"PPMA_WORKERS_COMPACT_FLOOR": "-5"}).compact_floor == COMPACT_FLOOR


def test_deltas_that_pass_the_threshold_compact_before_the_next_mission() -> None:
    async def scenario() -> None:
        state = h.store()
        await h.dispatch(state, "d1", compact_floor=0)
        await h.review(state, "d1", compact_floor=0)
        idle = await h.worker(state)
        await h.commit(
            state,
            {
                track_key(idle.watermark + 1): {
                    "text": LONG,
                    "sources": [h.CODE.model_dump(mode="json")],
                }
            },
        )
        routed = await h.dispatch(state, "d2", compact_floor=0)
        assert routed.run
        after = await h.worker(state)
        assert len(after.transcript) == 1, "the next input pays one full prefix"
        assert after.running == "d2"
        assert after.watermark >= idle.watermark + 1

    asyncio.run(scenario())


def test_settings_reject_a_factor_below_one_and_read_the_environment() -> None:
    with pytest.raises(ValueError, match="compaction factor"):
        WorkerSettings(compact_factor=0.5)
    assert worker_settings({}).compact_factor == COMPACT_FACTOR
    assert worker_settings({"PPMA_WORKERS_COMPACT_AT": "1.5"}).compact_factor == 1.5
    assert worker_settings({"PPMA_WORKERS_COMPACT_AT": "x"}).compact_factor == COMPACT_FACTOR


@pytest.mark.parametrize("value", ["nan", "inf", "1e400"])
def test_a_factor_that_is_not_finite_keeps_the_default(value: str) -> None:
    with pytest.raises(ValueError, match="compaction factor"):
        WorkerSettings(compact_factor=float(value))
    assert worker_settings({"PPMA_WORKERS_COMPACT_AT": value}).compact_factor == COMPACT_FACTOR


def test_settings_read_the_lifecycle_tunables_from_the_environment() -> None:
    from datetime import timedelta

    from ppma.core.workers.settings import CAP, IDLE_AFTER

    with pytest.raises(ValueError, match="idle timeout"):
        WorkerSettings(idle_after=timedelta(0))
    with pytest.raises(ValueError, match="cap below 1"):
        WorkerSettings(cap=0)
    assert worker_settings({}).idle_after == IDLE_AFTER
    assert worker_settings({}).cap == CAP
    tuned = worker_settings({"PPMA_WORKERS_IDLE_DAYS": "14", "PPMA_WORKERS_CAP": "64"})
    assert tuned.idle_after == timedelta(days=14)
    assert tuned.cap == 64
    unreadable = worker_settings({"PPMA_WORKERS_IDLE_DAYS": "soon", "PPMA_WORKERS_CAP": "many"})
    assert unreadable.idle_after == IDLE_AFTER
    assert unreadable.cap == CAP


@pytest.mark.parametrize(
    "env",
    [
        {"PPMA_WORKERS_CAP": "inf"},
        {"PPMA_WORKERS_CAP": "1e400"},
        {"PPMA_WORKERS_IDLE_DAYS": "inf"},
        {"PPMA_WORKERS_IDLE_DAYS": "1000000000"},
    ],
)
def test_an_overflowing_lifecycle_value_keeps_the_defaults(env: dict[str, str]) -> None:
    from ppma.core.workers.settings import CAP, IDLE_AFTER

    tuned = worker_settings(env)
    assert tuned.cap == CAP
    assert tuned.idle_after == IDLE_AFTER


def test_one_unreadable_tunable_keeps_the_others() -> None:
    from datetime import timedelta

    from ppma.core.workers.settings import IDLE_AFTER

    tuned = worker_settings(
        {"PPMA_WORKERS_CAP": "64", "PPMA_WORKERS_IDLE_DAYS": "soon", "PPMA_WORKERS_COMPACT_AT": "3"}
    )
    assert tuned.cap == 64
    assert tuned.idle_after == IDLE_AFTER
    assert tuned.compact_factor == 3.0
    assert worker_settings({"PPMA_WORKERS_IDLE_DAYS": "0"}).idle_after == IDLE_AFTER
    assert worker_settings({"PPMA_WORKERS_IDLE_DAYS": "2"}).idle_after == timedelta(days=2)
