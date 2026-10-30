"""Zero-network GraphQL CAS and competing-writer refusals for #1284."""

from __future__ import annotations

import socket
from collections.abc import Mapping
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_cadence import Decision
from scripts.ci_cadence_pointer_cas import (
    POINTER,
    ZERO,
    TransportError,
    attempt_cas,
    cas_request,
)

A, B, C = "a" * 40, "b" * 40, "c" * 40
OLD, NEW = "weekly-2026-10-19", "weekly-2026-10-26"
PROOF = Decision("PASS", "authenticated full Weekly", B, NEW, "f" * 64)
NODE = "R_kgDONeWJbw"


class FakeCAS:
    def __init__(
        self,
        *,
        pointer: str | None = A,
        lose_reply: bool = False,
        runtime_reply: bool = False,
        newer_after_post: bool = False,
        read_node: str = NODE,
        race_on_confirm: bool = False,
    ) -> None:
        self.pointer = pointer
        self.lose_reply = lose_reply
        self.runtime_reply = runtime_reply
        self.newer_after_post = newer_after_post
        self.read_node = read_node
        self.race_on_confirm = race_on_confirm
        self.refs = {OLD: A, NEW: B}
        self.posts: list[Mapping[str, Any]] = []
        self.rereads = 0
        self.ref_reads = 0

    def post(self, payload: Mapping[str, Any]) -> None:
        self.posts.append(payload)
        update = payload["variables"]["input"]["refUpdates"][0]
        expected = update["beforeOid"]
        actual = self.pointer if self.pointer is not None else ZERO
        if actual != expected:
            raise TransportError("CAS conflict: concurrent writer won")
        self.pointer = update["afterOid"]
        if self.newer_after_post:
            self.refs["weekly-2026-11-02"] = C
        if self.runtime_reply:
            raise TransportError("transport response lost")
        if self.lose_reply:
            raise OSError("response lost after atomic commit")

    def read(self) -> tuple[str, str | None]:
        self.rereads += 1
        return self.read_node, self.pointer

    def read_refs(self) -> tuple[str, Mapping[str, str], bool]:
        self.ref_reads += 1
        if self.race_on_confirm and self.ref_reads == 2:
            # Another writer changes the pointer between the two reads.
            self.pointer = C
        return self.read_node, dict(self.refs), True


def attempt(gh: FakeCAS, **overrides: Any) -> Decision:
    options: dict[str, Any] = {
        "post_graphql": gh.post,
        "read_pointer": gh.read,
        "read_checkpoints": gh.read_refs,
        "repository_node_id": NODE,
        "proof": PROOF,
        "checkpoint_refs": {OLD: A, NEW: B},
        "current_pointer_sha": A,
        "current_is_ancestor": True,
        "refs_complete": True,
        "policy_approved": True,
    }
    options.update(overrides)
    return attempt_cas(**options)


def test_exact_server_atomic_precondition_and_no_rest_patch() -> None:
    gh = FakeCAS()
    with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        result = attempt(gh)
    assert result.state == "PASS"
    assert gh.pointer == B
    assert gh.rereads == 3
    assert gh.ref_reads == 3
    assert len(gh.posts) == 1
    payload = gh.posts[0]
    assert "updateRefs" in payload["query"]
    assert payload["variables"]["input"]["repositoryId"] == NODE
    assert payload["variables"]["input"]["refUpdates"] == [
        {"name": POINTER, "beforeOid": A, "afterOid": B, "force": False}
    ]
    assert "Authorization" not in str(payload)


def test_missing_pointer_uses_zero_oid_create_cas() -> None:
    gh = FakeCAS(pointer=None)
    result = attempt(gh, current_pointer_sha=None, current_is_ancestor=None)
    assert result.state == "PASS"
    assert gh.posts[0]["variables"]["input"]["refUpdates"][0]["beforeOid"] == ZERO


def test_lost_reply_rereads_without_retrying() -> None:
    gh = FakeCAS(lose_reply=True)
    assert attempt(gh).state == "PASS"
    assert len(gh.posts) == 1
    assert gh.rereads == 3


def test_stale_writer_cannot_regress_pointer_and_does_not_retry() -> None:
    gh = FakeCAS(pointer=C)
    result = attempt(gh)
    assert result.state == "BLOCKED"
    assert gh.pointer == C
    assert gh.posts == []
    assert gh.rereads == 1


def test_duplicate_event_never_writes() -> None:
    gh = FakeCAS(pointer=B)
    result = attempt(gh, current_pointer_sha=B)
    assert result.state == "PASS"
    assert gh.posts == []
    assert gh.rereads == 2
    assert gh.ref_reads == 2


def test_no_write_snapshot_is_rechecked_before_pass() -> None:
    gh = FakeCAS(pointer=C)
    assert attempt(gh, current_pointer_sha=B).state == "BLOCKED"
    assert gh.posts == []
    assert gh.rereads == 2


def test_newer_checkpoint_arriving_during_cas_blocks_latest_claim() -> None:
    gh = FakeCAS(newer_after_post=True)
    assert attempt(gh).state == "BLOCKED"
    assert gh.pointer == B
    assert len(gh.posts) == 1
    assert gh.ref_reads == 2


def test_runtime_transport_error_after_commit_is_rechecked() -> None:
    gh = FakeCAS(runtime_reply=True)
    assert attempt(gh).state == "PASS"
    assert len(gh.posts) == 1
    assert gh.rereads == 3


@pytest.mark.parametrize(
    "overrides",
    [
        {"policy_approved": False},
        {"refs_complete": False},
        {"current_is_ancestor": False},
        {"current_is_ancestor": None},
        {"checkpoint_refs": {OLD: A}},
        {"checkpoint_refs": {OLD: A, NEW: C}},
        {"checkpoint_refs": {OLD: A, NEW: B, "weekly-2026-11-02": C}},
        {"proof": Decision("FAIL", "red", B, NEW, "f" * 64)},
        {"proof": Decision("PASS", "unproved", B, NEW)},
    ],
)
def test_invalid_or_unproved_input_never_calls_graphql(
    overrides: dict[str, Any],
) -> None:
    gh = FakeCAS()
    assert attempt(gh, **overrides).state == "BLOCKED"
    assert gh.posts == []
    assert gh.rereads == 0


@pytest.mark.parametrize(
    ("before", "after", "node"),
    [
        ("short", B, NODE),
        (A, "short", NODE),
        (A, A, NODE),
        (A, B, "bad node id"),
        (None, B, ""),
    ],
)
def test_malformed_cas_request_is_refused(before: str | None, after: str, node: str) -> None:
    with pytest.raises(ValueError, match=r"invalid|duplicate"):
        cas_request(repository_node_id=node, before_sha=before, after_sha=after)


def test_bad_node_id_prevents_any_post() -> None:
    gh = FakeCAS()
    assert attempt(gh, repository_node_id="bad node id").state == "BLOCKED"
    assert gh.posts == []


@pytest.mark.parametrize("snapshot", [A, B])
def test_repository_mismatch_blocks_write_and_duplicate(snapshot: str) -> None:
    gh = FakeCAS(pointer=snapshot, read_node="R_kgDOOTHER")
    result = attempt(
        gh,
        current_pointer_sha=snapshot,
        current_is_ancestor=True if snapshot == A else None,
    )
    assert result.state == "BLOCKED"
    assert "repository identity mismatch" in result.reason
    assert gh.posts == []


def test_invalid_repository_id_blocks_duplicate_without_any_reads() -> None:
    gh = FakeCAS(pointer=B)
    result = attempt(gh, current_pointer_sha=B, repository_node_id="invalid node id")
    assert result.state == "BLOCKED"
    assert gh.posts == []
    assert gh.rereads == 0


def test_malformed_read_callback_is_a_programming_error_not_transport_block() -> None:
    gh = FakeCAS()
    with pytest.raises((TypeError, ValueError)):
        attempt(gh, read_pointer=lambda: "wrong callback shape")
    assert gh.posts == []


def test_programming_error_in_post_is_not_hidden() -> None:
    gh = FakeCAS()

    def bad_post(_payload: Mapping[str, Any]) -> None:
        raise RuntimeError("programming error")

    with pytest.raises(RuntimeError, match="programming error"):
        attempt(gh, post_graphql=bad_post)
    assert gh.pointer == A


def test_namespace_changed_before_write_refuses_without_mutation() -> None:
    gh = FakeCAS()
    gh.refs["weekly-2026-11-02"] = C
    result = attempt(gh)
    assert result.state == "BLOCKED"
    assert "namespace changed" in result.reason
    assert gh.posts == []


def test_repository_switch_after_write_blocks_confirmation() -> None:
    gh = FakeCAS()

    def post_then_switch(payload: Mapping[str, Any]) -> None:
        gh.post(payload)
        gh.read_node = "R_kgDOOTHER"

    result = attempt(gh, post_graphql=post_then_switch)
    assert result.state == "BLOCKED"
    assert "repository identity mismatch" in result.reason
    assert gh.pointer == B
    assert len(gh.posts) == 1


def test_bad_checkpoint_callback_shape_is_not_hidden() -> None:
    gh = FakeCAS()
    with pytest.raises((TypeError, ValueError)):
        attempt(gh, read_checkpoints=lambda: (dict(gh.refs), True))
    assert gh.posts == []


def test_legacy_padded_repository_node_id_is_valid() -> None:
    legacy = "MDEwOlJlcG9zaXRvcnkxMjk0MDc5OQ=="
    gh = FakeCAS(read_node=legacy)
    assert attempt(gh, repository_node_id=legacy).state == "PASS"
    assert gh.posts[0]["variables"]["input"]["repositoryId"] == legacy


def test_concurrent_pointer_change_between_confirmation_reads_blocks() -> None:
    gh = FakeCAS(race_on_confirm=True)
    result = attempt(gh)
    assert result.state == "BLOCKED"
    assert "pointer changed during post-CAS" in result.reason
    assert gh.pointer == C
    assert len(gh.posts) == 1
    assert gh.rereads == 3


def test_duplicate_confirmation_race_is_blocked_without_write() -> None:
    gh = FakeCAS(pointer=B, race_on_confirm=True)

    # No pre-CAS listing: the first listing occurs during confirmation.
    # Inject a competing writer at that first listing instead.
    def racing_refs() -> tuple[str, Mapping[str, str], bool]:
        gh.pointer = C
        return gh.read_node, dict(gh.refs), True

    result = attempt(gh, current_pointer_sha=B, read_checkpoints=racing_refs)
    assert result.state == "BLOCKED"
    assert gh.posts == []


def test_new_checkpoint_between_confirmation_namespace_reads_blocks() -> None:
    gh = FakeCAS()
    reads = 0

    def racing_refs() -> tuple[str, Mapping[str, str], bool]:
        nonlocal reads
        reads += 1
        # First read precedes the write; a new checkpoint appears only
        # at the second confirmation read.
        if reads == 3:
            gh.refs["weekly-2026-11-02"] = C
        return gh.read_node, dict(gh.refs), True

    result = attempt(gh, read_checkpoints=racing_refs)
    assert result.state == "BLOCKED"
    assert "checkpoint namespace changed during post-CAS confirmation" in result.reason
    assert gh.pointer == B
    assert len(gh.posts) == 1


def test_duplicate_no_write_namespace_race_blocks() -> None:
    gh = FakeCAS(pointer=B)
    reads = 0

    def racing_refs() -> tuple[str, Mapping[str, str], bool]:
        nonlocal reads
        reads += 1
        if reads == 2:
            gh.refs["weekly-2026-11-02"] = C
        return gh.read_node, dict(gh.refs), True

    result = attempt(gh, current_pointer_sha=B, read_checkpoints=racing_refs)
    assert result.state == "BLOCKED"
    assert gh.posts == []
