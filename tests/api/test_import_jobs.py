"""#611: an import job in plain words, and which import may offer to read its files again."""

from typing import Any

from ppma.api.import_jobs import job, offers
from ppma_contracts.envelope import ResourceRef

REFUSED = (
    "chunk 1: ingest.batch_extract: task=ingest.batch_extract: openai (cloud) is not cleared "
    "for financial, health, personal; nothing was sent"
)


def _closed(**extra: Any) -> dict[str, Any]:
    return {
        "status": "closed",
        "source": "the PPMA app: diet-history.json, mail-history.json",
        "chunks": [["a"]],
        "entries_created": 0,
        "failures": [],
        **extra,
    }


def test_an_engine_refusal_reads_as_what_the_agent_may_not_see() -> None:
    seen = job("01A", _closed(failures=[REFUSED]))
    assert seen["file_name"] == "diet-history.json, mail-history.json"
    assert seen["detail"] == (
        "PPMA learned nothing from these files yet. PPMA's agent (openai) may not see financial, "
        "health or personal details, so PPMA skipped part 1 of 1 of these files. Nothing was sent."
    )
    assert seen["reasons"] == [REFUSED]
    assert seen["can_read_again"] is True


def test_what_was_learned_is_counted_per_import() -> None:
    assert job("01A", _closed(entries_created=1))["detail"] == (
        "PPMA learned 1 thing from these files."
    )
    assert job("01A", _closed(entries_created=4))["detail"] == (
        "PPMA learned 4 things from these files."
    )
    assert job("01A", _closed(entries_created=4))["can_read_again"] is False


def test_other_failures_name_the_parts_and_keep_the_raw_text_aside() -> None:
    failures = ["chunk 2: ingest.batch_extract: boom", "chunk 3: ingest.batch_extract: boom"]
    seen = job("01A", _closed(chunks=[["a"], ["b"], ["c"]], entries_created=2, failures=failures))
    assert seen["detail"] == (
        "PPMA learned 2 things from these files. "
        "PPMA's agent could not read parts 2 and 3 of 3: it ran into an error."
    )
    assert seen["reasons"] == failures
    failed = job("01A", {"status": "failed", "failures": ["the batch failed for good"]})
    assert failed["detail"] == "PPMA's agent could not read these files: it ran into an error."
    assert failed["can_read_again"] is True


def _ref(digest: str) -> ResourceRef:
    return ResourceRef(uri=f"files://sha256/{digest}", mime_type="application/json")


def _job(import_id: str, hour: int, status: str = "done", offer: bool = True) -> dict[str, Any]:
    return {
        "import_id": import_id,
        "file_name": "a.json",
        "status": status,
        "created_at": f"2026-10-18T{hour:02d}:00:00+00:00",
        "can_read_again": offer,
    }


def test_only_the_newest_import_of_the_same_files_offers_to_read_them_again() -> None:
    jobs = [_job("old", 9), _job("new", 10)]
    assert offers(jobs, {"old": [_ref("aa")], "new": [_ref("aa")]}, {}) == {"new"}
    # A same-named file with other content is a different import.
    assert offers(jobs, {"old": [_ref("aa")], "new": [_ref("cc")]}, {}) == {"old", "new"}
    # Read-again that went through: neither offers.
    done = [_job("old", 9), _job("new", 10, offer=False)]
    assert offers(done, {"old": [_ref("aa")], "new": [_ref("aa")]}, {}) == set()


def test_a_read_again_takes_the_offer_over_before_its_session_is_recorded() -> None:
    files = {"old": [_ref("aa")]}
    assert offers([_job("old", 9)], files, {"new": "old"}) == set()
    queued = [_job("old", 9), _job("new", 10, status="queued", offer=False)]
    assert offers(queued, {**files, "new": None}, {"new": "old"}) == set()


def test_a_read_again_that_ended_with_no_files_leaves_the_offer_where_it_was() -> None:
    jobs = [_job("old", 9), _job("new", 10, status="failed")]
    assert offers(jobs, {"old": [_ref("aa")], "new": None}, {"new": "old"}) == {"old"}
    # An import with no kept files has nothing to read again.
    assert offers([_job("old", 9)], {"old": None}, {}) == set()


def test_mixed_and_unnumbered_failures_are_all_said() -> None:
    failures = [REFUSED, "the batch failed for good"]
    seen = job("01A", {"status": "failed", "chunks": [["a"]], "failures": failures})
    assert seen["detail"].endswith("Nothing was sent. Then the import stopped on an error.")
    no_chunks = job("01A", {"status": "failed", "failures": ["chunk 2: boom"]})
    assert no_chunks["detail"] == "PPMA's agent could not read part 2: it ran into an error."
    assert job("01A", _closed(entries_created=None))["detail"].startswith("PPMA learned nothing")
