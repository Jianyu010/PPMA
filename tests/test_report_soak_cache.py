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
