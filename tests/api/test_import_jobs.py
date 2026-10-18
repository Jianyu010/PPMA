"""#611: an import job in plain words, and which import may offer to read its files again."""

from typing import Any

from ppma.api.import_jobs import job, superseded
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


def test_only_the_newest_import_of_the_same_files_offers_to_read_them_again() -> None:
    jobs = [
        {"import_id": "old", "file_name": "a.json", "created_at": "2026-10-18T09:00:00+00:00"},
        {"import_id": "new", "file_name": "a.json", "created_at": "2026-10-18T10:00:00+00:00"},
        {"import_id": "other", "file_name": "b.json", "created_at": "2026-10-18T11:00:00+00:00"},
    ]
    files = {"old": [_ref("aa")], "new": [_ref("aa")], "other": [_ref("bb")]}
    assert superseded(jobs, files) == {"old"}
    # A same-named file with other content is a different import.
    assert superseded(jobs, {**files, "new": [_ref("cc")]}) == set()
    # A read-again not split into parts yet already takes the offer over, by its file names.
    assert superseded(jobs, {**files, "new": None}) == {"old"}
