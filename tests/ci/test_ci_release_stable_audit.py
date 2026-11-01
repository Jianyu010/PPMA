"""Zero-network negative tests for the report-only release stable-ref audit (#1284)."""

from __future__ import annotations

import socket
from typing import cast
from unittest.mock import patch

from scripts.ci_release_stable_audit import compare, inventory

A = "a" * 40
B = "b" * 40
REF = "refs/tags/ppma-v0.1.0"
NEXT = "refs/tags/ppma-v0.2.0"


class FakeGH:
    def __init__(
        self,
        refs: list[dict[str, object]] | None = None,
        *,
        rounds: list[list[dict[str, object]]] | None = None,
        page_size: int = 100,
    ) -> None:
        self.page_size = page_size
        default = refs if refs is not None else [self.tag(REF, A)]
        self.rounds = rounds if rounds is not None else [default]
        self.calls = 0
        self.round = -1

    @staticmethod
    def tag(name: str, sha: str, *, kind: str = "commit") -> dict[str, object]:
        return {"ref": name, "object": {"type": kind, "sha": sha}}

    def call(self, method: str, path: str) -> object:
        assert method == "GET"
        if path.startswith("/git/ref/tags/"):
            self.calls += 1
            name = path.removeprefix("/git/ref/tags/")
            refs = self.rounds[min(self.round, len(self.rounds) - 1)]
            for ref in refs:
                if ref["ref"] == f"refs/tags/{name}":
                    return {"ref": ref["ref"], "object": ref["object"]}
            return {}
        assert path.startswith("/tags?per_page=100&page=")
        page = int(path.rsplit("=", 1)[-1])
        if page == 1:
            self.round += 1
        self.calls += 1
        refs = self.rounds[min(self.round, len(self.rounds) - 1)]
        chunk = refs[(page - 1) * self.page_size : page * self.page_size]
        return [
            {
                "name": str(ref["ref"]).removeprefix("refs/tags/"),
                # Real REST /tags commit entries have sha/url, not type.
                "commit": {"sha": cast(dict[str, str], ref["object"])["sha"]},
            }
            for ref in chunk
        ]


def sample(gh: FakeGH | None = None, *, attempt: int = 2) -> dict[str, object]:
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
        return inventory(gh or FakeGH(), run_id=100, attempt=attempt, sha=A)


def test_nightly_tags_are_not_stable() -> None:
    result = sample(FakeGH([FakeGH.tag(REF, A), FakeGH.tag("refs/tags/ppma-v0.1.21", B)]))
    assert result["state"] == "OBSERVED"
    assert result["stable_refs"] == {REF: A}
    digest = result["inventory_sha256"]
    assert isinstance(digest, str)
    assert len(digest) == 64


def test_failed_publish_with_no_new_stable_tags_is_only_an_observation() -> None:
    before = sample()
    after = sample()
    result = compare(before, after, publish_outcome="failure")
    assert result["state"] == "NO_NEW_STABLE_TAGS_OBSERVED"
    assert result["new_stable_tags"] == []
    assert result["candidate_failure_proven"] is False
    assert result["stable_release_authorized"] is False
    assert result["run_id"] == 100
    assert result["attempt"] == 2


def test_failed_publish_with_added_stable_tag_is_alert_not_pass() -> None:
    before = sample()
    after = sample(FakeGH([FakeGH.tag(REF, A), FakeGH.tag(NEXT, B)]))
    result = compare(before, after, publish_outcome="failure")
    assert result["state"] == "ALERT"
    assert result["new_stable_tags"] == [{"ref": NEXT, "sha": B}]
    assert result["stable_release_authorized"] is False


def test_moved_or_deleted_stable_tag_is_always_alert() -> None:
    before = sample()
    for refs in ([FakeGH.tag(REF, B)], []):
        result = compare(before, sample(FakeGH(refs)), publish_outcome="success")
        assert result["state"] == "ALERT"
        assert result["removed_or_moved_tags"]


def test_missing_or_stale_before_snapshot_blocks() -> None:
    before, after = sample(), sample()
    assert compare(None, after, publish_outcome="failure")["state"] == "BLOCKED"
    assert compare(before, None, publish_outcome="failure")["state"] == "BLOCKED"
    assert compare(before, sample(attempt=3), publish_outcome="failure")["state"] == "BLOCKED"
    before["inventory_sha256"] = "0" * 64
    assert compare(before, after, publish_outcome="failure")["state"] == "BLOCKED"


def test_bad_or_truncated_ref_inventory_blocks_without_leaking_api_errors() -> None:
    cases = (
        [FakeGH.tag("refs/tags/ppma-v0.1.bad", A)],
        [FakeGH.tag(REF, "bad")],
        [FakeGH.tag(REF, A, kind="tag")],
        [FakeGH.tag(REF, A), FakeGH.tag(REF, A)],
        [FakeGH.tag(REF, A)] * 1000,
    )
    for refs in cases:
        assert sample(FakeGH(refs))["state"] == "BLOCKED"
    assert sample(FakeGH([]))["state"] == "OBSERVED"


def test_invalid_identity_calls_no_github_api() -> None:
    gh = FakeGH()
    result = inventory(gh, run_id=0, attempt=1, sha=A)
    assert result["state"] == "BLOCKED"
    assert gh.calls == 0


def test_skipped_or_unknown_publish_does_not_claim_no_new_tags() -> None:
    before, after = sample(), sample()
    for outcome in ("skipped", "unknown", "cancelled"):
        assert compare(before, after, publish_outcome=outcome)["state"] == "BLOCKED"


def test_failed_prepare_cannot_make_unknown_publish_a_no_new_observation() -> None:
    before, after = sample(), sample()
    for outcome in ("skipped", "unknown", "cancelled"):
        result = compare(before, after, publish_outcome=outcome, prepare_outcome="failure")
        assert result["state"] == "BLOCKED"
        assert result["reason"] == "publish outcome unavailable"
        assert result["new_stable_tags"] == []
        assert result["candidate_failure_proven"] is False
        assert result["stable_release_authorized"] is False


def test_successful_noop_publish_reports_no_stable_ref_change() -> None:
    before, after = sample(), sample()
    result = compare(before, after, publish_outcome="success", prepare_outcome="success")
    assert result["state"] == "OBSERVED"
    assert result["new_stable_tags"] == []
    assert result["removed_or_moved_tags"] == []
    assert result["reason"] == "no stable ref changed during this run"
    assert result["candidate_failure_proven"] is False


def test_successful_publish_with_new_stable_tag_reports_addition() -> None:
    before = sample()
    after = sample(FakeGH([FakeGH.tag(REF, A), FakeGH.tag(NEXT, B)]))
    result = compare(before, after, publish_outcome="success", prepare_outcome="success")
    assert result["state"] == "OBSERVED"
    assert result["new_stable_tags"] == [{"ref": NEXT, "sha": B}]
    assert result["reason"] == "stable ref added; release proof assessed elsewhere"
    assert result["candidate_failure_proven"] is False


def test_failed_prepare_without_new_tag_is_not_candidate_proof() -> None:
    before, after = sample(), sample()
    result = compare(before, after, publish_outcome="success", prepare_outcome="failure")
    assert result["state"] == "NO_NEW_STABLE_TAGS_OBSERVED"
    assert result["prepare_outcome"] == "failure"
    assert result["candidate_failure_proven"] is False


def test_successful_publish_then_failed_prepare_does_not_raise_false_alert() -> None:
    before = sample()
    after = sample(FakeGH([FakeGH.tag(REF, A), FakeGH.tag(NEXT, B)]))
    result = compare(before, after, publish_outcome="success", prepare_outcome="failure")
    assert result["state"] == "OBSERVED"
    assert result["new_stable_tags"] == [{"ref": NEXT, "sha": B}]
    assert result["reason"] == "stable ref added; release proof assessed elsewhere"
    assert result["candidate_failure_proven"] is False
    assert result["stable_release_authorized"] is False


def test_failed_publish_with_added_tag_remains_alert_even_if_prepare_succeeds() -> None:
    before = sample()
    after = sample(FakeGH([FakeGH.tag(REF, A), FakeGH.tag(NEXT, B)]))
    result = compare(before, after, publish_outcome="failure", prepare_outcome="success")
    assert result["state"] == "ALERT"
    assert result["new_stable_tags"] == [{"ref": NEXT, "sha": B}]
    assert result["candidate_failure_proven"] is False


def test_skipped_publish_with_added_tag_is_alert_even_if_prepare_failed() -> None:
    before = sample()
    after = sample(FakeGH([FakeGH.tag(REF, A), FakeGH.tag(NEXT, B)]))
    result = compare(before, after, publish_outcome="skipped", prepare_outcome="failure")
    assert result["state"] == "ALERT"
    assert result["candidate_failure_proven"] is False


def test_successful_publish_with_moved_tag_has_accurate_alert_reason() -> None:
    before = sample()
    after = sample(FakeGH([FakeGH.tag(REF, B)]))
    result = compare(before, after, publish_outcome="success", prepare_outcome="success")
    assert result["state"] == "ALERT"
    assert result["reason"] == "stable ref removed or moved; investigate"


def test_more_than_one_thousand_nightly_tags_remain_a_complete_observation() -> None:
    nightly = [FakeGH.tag(f"refs/tags/ppma-v0.1.{n}", A) for n in range(1, 1102)]
    gh = FakeGH([FakeGH.tag(REF, A), *nightly])
    result = sample(gh)
    assert result["state"] == "OBSERVED"
    assert result["stable_refs"] == {REF: A}
    assert gh.calls == 28  # 12 data pages + empty page, twice; 2 stable ref reads


def test_exact_full_page_fetches_next_page_before_claiming_complete() -> None:
    refs = [FakeGH.tag(f"refs/tags/ppma-v0.1.{n}", A) for n in range(1, 100)]
    gh = FakeGH([FakeGH.tag(REF, A), *refs])
    assert sample(gh)["state"] == "OBSERVED"
    assert gh.calls == 6  # full page + empty page twice; 2 stable ref reads


def test_drift_between_scans_blocks_even_when_stable_tags_are_unchanged() -> None:
    first = [FakeGH.tag(REF, A), FakeGH.tag("refs/tags/ppma-v0.1.1", A)]
    second = [FakeGH.tag(REF, A), FakeGH.tag("refs/tags/ppma-v0.1.2", A)]
    assert sample(FakeGH(rounds=[first, second]))["state"] == "BLOCKED"


def test_changed_stable_tag_between_scans_blocks() -> None:
    assert sample(FakeGH(rounds=[[FakeGH.tag(REF, A)], [FakeGH.tag(REF, B)]]))["state"] == "BLOCKED"


def test_duplicate_across_page_boundary_blocks() -> None:
    refs = [FakeGH.tag(f"refs/tags/ppma-v0.1.{n}", A) for n in range(1, 101)]
    refs.append(FakeGH.tag("refs/tags/ppma-v0.1.1", A))
    assert sample(FakeGH(refs))["state"] == "BLOCKED"


def test_malformed_second_page_blocks() -> None:
    refs = [FakeGH.tag(f"refs/tags/ppma-v0.1.{n}", A) for n in range(1, 101)]
    refs.append(FakeGH.tag("refs/tags/ppma-v0.1.101", "bad"))
    assert sample(FakeGH(refs))["state"] == "BLOCKED"


def test_explicit_page_cap_blocks_instead_of_truncating() -> None:
    refs = [FakeGH.tag(f"refs/tags/ppma-v0.1.{n}", A) for n in range(1, 10002)]
    assert sample(FakeGH(refs))["state"] == "BLOCKED"


def test_short_page_does_not_end_scan_when_server_clamps_page_size() -> None:
    refs = [FakeGH.tag(REF, A)]
    refs.extend(FakeGH.tag(f"refs/tags/ppma-v0.1.{n}", A) for n in range(1, 130))
    gh = FakeGH(refs, page_size=30)
    result = sample(gh)
    assert result["state"] == "OBSERVED"
    assert result["stable_refs"] == {REF: A}
    assert gh.calls == 14  # five data pages + empty page twice; 2 stable ref reads


def test_unrelated_tag_drift_does_not_block_ppma_stable_audit() -> None:
    first = [FakeGH.tag(REF, A), FakeGH.tag("refs/tags/unrelated-a", A)]
    second = [FakeGH.tag(REF, A), FakeGH.tag("refs/tags/unrelated-b", B)]
    result = sample(FakeGH(rounds=[first, second]))
    assert result["state"] == "OBSERVED"
    assert result["stable_refs"] == {REF: A}


def test_exactly_ten_thousand_tags_allow_empty_confirmation_page() -> None:
    refs = [FakeGH.tag(f"refs/tags/ppma-v0.1.{n}", A) for n in range(1, 10001)]
    gh = FakeGH(refs)
    result = sample(gh)
    assert result["state"] == "OBSERVED"
    assert result["stable_refs"] == {}
    assert gh.calls == 202  # 100 full pages + empty page, twice


def test_clamped_pages_above_one_hundred_still_reach_complete_inventory() -> None:
    # A 30-item server clamp needs 101 data pages for only 3,001 tags.
    # The cap must count tags, not pages, and still require an empty page.
    refs = [FakeGH.tag(REF, A)]
    refs.extend(FakeGH.tag(f"refs/tags/ppma-v0.1.{n}", A) for n in range(1, 3001))
    gh = FakeGH(refs, page_size=30)
    result = sample(gh)
    assert result["state"] == "OBSERVED"
    assert result["stable_refs"] == {REF: A}
    assert gh.calls == 206  # 101 data pages + empty page twice; 2 stable ref reads


def test_real_tag_listing_shape_has_no_type_field() -> None:
    gh = FakeGH()
    assert gh.call("GET", "/tags?per_page=100&page=1") == [
        {"name": "ppma-v0.1.0", "commit": {"sha": A}}
    ]


def test_stable_git_ref_mismatch_or_annotated_tag_blocks() -> None:
    class BadStableRefGH(FakeGH):
        def __init__(self, bad_ref: object) -> None:
            super().__init__()
            self.bad_ref = bad_ref

        def call(self, method: str, path: str) -> object:
            response = super().call(method, path)
            if path.startswith("/git/ref/tags/"):
                return self.bad_ref
            return response

    for bad_ref in (
        {"ref": REF, "object": {"type": "tag", "sha": B}},
        {"ref": REF, "object": {"type": "commit", "sha": B}},
        {"ref": NEXT, "object": {"type": "commit", "sha": A}},
        {"ref": REF, "object": {"sha": A}},
        {"ref": REF, "object": None},
        {},
    ):
        assert sample(BadStableRefGH(bad_ref))["state"] == "BLOCKED"
