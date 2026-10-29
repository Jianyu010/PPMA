"""Offline report regression: no paid inference, no prompt or trace-token leakage (#782)."""

from scripts.report_soak_cache import compare, report

NEW = (
    "2026-10-19 INFO ppma.core.asking: core ask completed "
    "task=ingest.gate wall_s=1.000 calls=1 "
    "input_tokens=100 output_tokens=20 cache_read_tokens=60 "
    "cache_write_tokens=20 token=deadbeef\n"
    "2026-10-19 INFO ppma.core.asking: core ask completed "
    "task=ingest.gate wall_s=1.000 calls=2 "
    "input_tokens=200 output_tokens=30 cache_read_tokens=160 "
    "cache_write_tokens=unknown token=beadfeed\n"
    "2026-10-19 INFO ppma.core.asking: core ask completed "
    "task=command.decide wall_s=2.000 calls=1 "
    "input_tokens=500 output_tokens=40 cache_read_tokens=unknown "
    "cache_write_tokens=unknown token=none\n"
)

OLD = (
    "2026-10-18 INFO ppma.core.asking: core ask completed "
    "task=ingest.extract wall_s=4.229 calls=1 "
    "input_tokens=1447 output_tokens=507 token=51238ab8\n"
)


def test_report_aggregates_each_task_and_marks_partial_cache_unknown() -> None:
    result = report(NEW, status={"inference": {"live": {"asks": 3}}})
    gate = result["tasks"]["ingest.gate"]
    assert gate["asks"] == 2
    assert gate["calls"] == 3
    assert gate["input_tokens"] == 300
    assert gate["output_tokens"] == 50
    assert gate["cache_read_tokens_reported"] == 220
    assert gate["cache_hit_ratio"] == 0.7333
    assert gate["cache_miss_tokens"] == 80
    assert gate["cache_write_unknown_asks"] == 1
    assert result["tasks"]["command.decide"]["cache_hit_ratio"] is None
    assert result["totals"]["status_consistent"] is True
    assert result["event_type_calls"] is None
    assert result["spend_usd_by_task"] is None
    assert "deadbeef" not in str(result)
    assert "beadfeed" not in str(result)


def test_older_log_format_and_missing_values_are_never_zero_cache_hits() -> None:
    result = report(OLD + "\napp says private content", status={"inference": {"live": {"asks": 2}}})
    extraction = result["tasks"]["ingest.extract"]
    assert extraction["cache_read_unknown_asks"] == 1
    assert extraction["cache_write_unknown_asks"] == 1
    assert extraction["cache_hit_ratio"] is None
    assert result["totals"]["status_consistent"] is False
    assert "private content" not in str(result)


def test_one_sided_provider_cache_field_is_not_silently_dropped() -> None:
    only_read = report(
        "core ask completed task=command.decide wall_s=1.0 calls=1 "
        "input_tokens=100 output_tokens=5 cache_read_tokens=80 token=none"
    )
    assert only_read["tasks"]["command.decide"]["cache_hit_ratio"] == 0.8
    assert only_read["tasks"]["command.decide"]["cache_write_unknown_asks"] == 1

    only_write = report(
        "core ask completed task=command.decide wall_s=1.0 calls=1 "
        "input_tokens=100 output_tokens=5 cache_write_tokens=50 token=none"
    )
    assert only_write["tasks"]["command.decide"]["cache_hit_ratio"] is None
    assert only_write["tasks"]["command.decide"]["cache_write_tokens_reported"] == 50


def test_inconsistent_cache_read_exceeding_total_input_is_not_reported_as_valid_ratio() -> None:
    invalid = report(
        "core ask completed task=ingest.gate wall_s=1 calls=1 "
        "input_tokens=10 output_tokens=2 cache_read_tokens=30 "
        "cache_write_tokens=0 token=none"
    )
    row = invalid["tasks"]["ingest.gate"]
    assert row["cache_hit_ratio"] is None
    assert row["cache_miss_tokens"] is None


def test_order_independent_cache_fields_with_extra_metadata_and_whitespace() -> None:
    log = (
        "core ask completed task=ingest.gate wall_s=1 calls=1 "
        "input_tokens=100 output_tokens=10  new_metric=ok "
        "cache_write_tokens=5  other_field=value cache_read_tokens=75 token=none"
    )
    row = report(log)["tasks"]["ingest.gate"]
    assert row["cache_hit_ratio"] == 0.75
    assert row["cache_miss_tokens"] == 25
    assert row["cache_read_tokens_reported"] == 75
    assert row["cache_write_tokens_reported"] == 5
    assert row["cache_read_unknown_asks"] == 0


def test_invalid_read_is_detected_per_ask_not_hidden_by_healthy_asks() -> None:
    anomalous = (
        "core ask completed task=ingest.gate wall_s=1 calls=1 "
        "input_tokens=10 output_tokens=1 cache_read_tokens=30 "
        "cache_write_tokens=0 token=none\n"
        "core ask completed task=ingest.gate wall_s=1 calls=1 "
        "input_tokens=100 output_tokens=1 cache_read_tokens=40 "
        "cache_write_tokens=0 token=none"
    )
    row = report(anomalous)["tasks"]["ingest.gate"]
    assert row["asks"] == 2
    assert row["cache_read_invalid_asks"] == 1
    assert row["cache_read_unknown_asks"] == 1
    assert row["cache_read_tokens_reported"] == 40
    assert row["cache_hit_ratio"] is None
    assert row["cache_miss_tokens"] is None


def test_changed_core_log_prefix_is_flagged_instead_of_silently_dropped() -> None:
    changed = (
        "core ask completed task=ingest.gate calls=1 wall_s=1.0 "
        "input_tokens=100 output_tokens=1 cache_read_tokens=75"
    )
    result = report(changed, status={"inference": {"live": {"asks": 1}}})
    assert result["tasks"] == {}
    assert result["totals"]["asks"] == 0
    assert result["totals"]["unparsed_core_completed_lines"] == 1
    assert result["totals"]["status_consistent"] is False


# The 2026-10-27 18:00 UTC Nightly's 14 completed asks, from that night's own soak log: the
# per-task rows #1959 quotes (input, cache-read). Splitting each task back into asks keeps the
# same totals, which is what makes this a reproduction rather than a restatement.
ARTIFACT_NIGHT = (
    ("command.decide", 7240, 4096),
    ("command.decide", 7608, 0),
    ("command.decide", 5499, 0),
    ("ingest.gate", 2594, 0),
    ("ingest.gate", 2304, 0),
    ("ingest.gate", 630, 0),
    ("ingest.extract", 1476, 0),
    ("ingest.extract", 1613, 0),
    ("ingest.extract", 1384, 0),
    ("ingest.extract", 1538, 0),
    ("ingest.jurisdiction", 5140, 2048),
    ("ingest.batch_jurisdiction", 5016, 2048),
    ("ingest.burst_jurisdiction", 5970, 640),
    ("ingest.batch_extract", 2582, 0),
)


def _night(*asks: tuple[str, int, int]) -> str:
    return "".join(
        f"2026-10-27 INFO ppma.core.asking: core ask completed task={task} wall_s=1.0 calls=1 "
        f"input_tokens={tokens} output_tokens=10 cache_read_tokens={read} "
        "cache_write_tokens=unknown token=secret123\n"
        for task, tokens, read in asks
    )


def test_the_quoted_night_is_reproduced_from_its_own_log() -> None:
    """#1959: 8,832 of 50,594 input cached (17.5%), 41,762 uncached, on 14 completed asks."""
    result = report(_night(*ARTIFACT_NIGHT))
    totals = result["totals"]
    assert totals["asks"] == 14
    assert totals["input_tokens"] == 50_594
    assert totals["cache_read_tokens_reported"] == 8_832
    assert totals["cache_read_reported_asks"] == 14
    assert totals["cache_read_coverage"] == 1.0
    assert totals["cache_miss_tokens"] == 41_762
    assert totals["cache_hit_ratio"] == 0.1746
    # One first ask per task, so a short single night cannot pretend to be a warm workload.
    assert totals["cold_start_asks"] == 7
    assert totals["warm_asks"] == 7
    tasks = result["tasks"]
    assert tasks["ingest.gate"]["cache_hit_ratio"] == 0.0
    assert tasks["ingest.extract"]["cache_hit_ratio"] == 0.0
    assert tasks["command.decide"]["cache_hit_ratio"] == 0.2013
    assert tasks["ingest.jurisdiction"]["cache_hit_ratio"] == 0.3984
    # Where the uncached input went: decide alone was 38.9% of it, gate + extract 27.6% more.
    assert tasks["command.decide"]["cache_miss_share_of_total"] == 0.3891
    assert (
        round(
            tasks["ingest.gate"]["cache_miss_share_of_total"]
            + tasks["ingest.extract"]["cache_miss_share_of_total"],
            4,
        )
        == 0.2763
    )
    assert tasks["command.decide"]["cold_start_asks"] == 1
    assert tasks["command.decide"]["warm_asks"] == 2
    assert "secret123" not in str(result)


def test_a_partial_read_coverage_never_becomes_a_smaller_miss_total() -> None:
    """A miss total over asks that did not report reads would understate the cost (#1959)."""
    partial = report(
        _night(("ingest.gate", 1000, 200))
        + _night(("ingest.gate", 1000, 0)).replace(
            "cache_read_tokens=0", "cache_read_tokens=unknown"
        )
    )
    assert partial["totals"]["cache_read_coverage"] == 0.5
    assert partial["totals"]["cache_miss_tokens"] is None
    assert partial["totals"]["cache_hit_ratio"] is None
    assert partial["tasks"]["ingest.gate"]["cache_miss_tokens"] is None
    assert partial["tasks"]["ingest.gate"]["cache_miss_share_of_total"] is None
    # The reported half is still stated, with the coverage that qualifies it.
    assert partial["totals"]["cache_read_tokens_reported"] == 200


def test_cassette_replay_hits_are_not_provider_cache_reads() -> None:
    """A Record/Replay `hits` count is a different counter and must not enter the ratio."""
    replayed = report("cassette replay answers=3 hits=3\n" + _night(("ingest.gate", 1000, 250)))
    assert replayed["totals"]["cache_read_tokens_reported"] == 250
    assert replayed["totals"]["cache_hit_ratio"] == 0.25
    assert replayed["totals"]["cache_miss_tokens"] == 750


def test_an_unparsed_completion_line_breaks_full_coverage() -> None:
    """A completion this fold cannot read is still an ask, so publish no miss total (#1959)."""
    truncated = "core ask completed task=ingest.gate calls=1\n"
    result = report(_night(("ingest.gate", 1000, 250)) + truncated)
    assert result["totals"]["unparsed_core_completed_lines"] == 1
    assert result["totals"]["asks"] == 1
    # Coverage over the asks that parsed is complete, which is exactly why it cannot decide alone.
    assert result["totals"]["cache_read_coverage"] == 1.0
    assert result["totals"]["cache_miss_tokens"] is None
    assert result["totals"]["cache_hit_ratio"] is None


def test_a_status_tally_that_disagrees_with_the_log_breaks_full_coverage() -> None:
    result = report(_night(("ingest.gate", 1000, 250)), status={"inference": {"live": {"asks": 2}}})
    assert result["totals"]["status_consistent"] is False
    assert result["totals"]["cache_miss_tokens"] is None
    assert result["totals"]["cache_hit_ratio"] is None


def test_the_cold_warm_note_warns_about_a_warm_miss() -> None:
    note = report(_night(("ingest.gate", 10, 0)))["cold_warm"]
    assert "warm miss is neither proven nor ruled out" in note


def test_compare_requires_both_nights_to_report_cache_reads() -> None:
    before = report(OLD)
    after = report(NEW)
    rows = compare(before, after)
    assert rows["ingest.extract"]["delta"] is None
    assert rows["ingest.gate"]["delta"] is None

    another = report(
        "core ask completed task=ingest.gate wall_s=3.0 calls=1 "
        "input_tokens=100 output_tokens=5 cache_read_tokens=80 "
        "cache_write_tokens=0 token=none"
    )
    compared = compare(after, another)
    assert compared["ingest.gate"]["delta"] == 0.0667
