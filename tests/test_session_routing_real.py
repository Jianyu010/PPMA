"""Offline tests for the real-data session-routing experiment (#785); synthetic DB only."""

import json
import sqlite3
from pathlib import Path

import pytest

from scripts.session_routing_real import (
    FRESH,
    _write_private,
    evaluate,
    fake_embed,
    load_events,
    main,
    ollama_embedder,
    replay,
    score,
)


def _db(path: Path, events: list[dict[str, object]], links: list[tuple[str, str, str]]) -> Path:
    db = sqlite3.connect(path)
    db.execute("create table events (space, seq, message_id, message_json, recorded_at)")
    db.execute("create table state (space, key, value_json, version, updated_at, provenance_json)")
    nodes = {str(e["id"]): "event" for e in events}
    for src, _, dst in links:
        nodes.setdefault(src, "decision" if src.startswith("d") else "entry")
        nodes.setdefault(dst, "entry")
    for seq, event in enumerate(events):
        db.execute(
            "insert into events values ('me', ?, ?, ?, '')", (seq, event["id"], json.dumps(event))
        )
    for node, kind in nodes.items():
        value = json.dumps({"node_id": node, "kind": kind})
        db.execute(
            "insert into state values ('me', ?, ?, 1, '', '{}')", (f"skeleton/nodes/{node}", value)
        )
    for src, kind, dst in links:
        db.execute(
            "insert into state values ('me', ?, ?, 1, '', '{}')",
            (f"skeleton/links/{src}/{kind}/{dst}", json.dumps({"kind": kind, "to": dst})),
        )
    db.commit()
    db.close()
    return path


def _issue(event_id: str, number: int, title: str, kind: str = "issue") -> dict[str, object]:
    payload = {"repo": "o/r", "number": number, "kind": kind, "title": title}
    return {"id": event_id, "type": "code.issue_opened", "payload": payload}


def test_pr_citing_an_issue_joins_its_lane_and_skeleton_routes_it(tmp_path: Path) -> None:
    db = _db(
        tmp_path / "p.sqlite",
        [
            _issue("e1", 785, "routing experiment"),
            _issue("e2", 856, "test: compare routers (#785)", kind="pr"),
            _issue("e3", 900, "unrelated window bug"),
        ],
        [("n1", "evidence", "e1"), ("d2", "caused", "e2"), ("d2", "produced", "n1")],
    )
    events, skipped = load_events(db)
    assert [e.lane for e in events] == ["code:o/r#785", "code:o/r#785", "code:o/r#900"]
    assert skipped == {}
    rows = replay(events, fake_embed([e.text for e in events]))
    assert [r["expected"] for r in rows] == [FRESH, "code:o/r#785", FRESH]
    assert [r["skeleton"] for r in rows] == [FRESH, "code:o/r#785", FRESH]
    assert [r["skeleton_reason"] for r in rows] == ["no match", "unique", "no links"]


def test_a_link_to_two_lanes_is_a_conflict_and_goes_fresh(tmp_path: Path) -> None:
    db = _db(
        tmp_path / "c.sqlite",
        [_issue("e1", 1, "a"), _issue("e2", 2, "b"), _issue("e3", 1, "a again")],
        [
            ("n1", "evidence", "e1"),
            ("n2", "evidence", "e2"),
            ("n1", "evidence", "e3"),
            ("n2", "evidence", "e3"),
        ],
    )
    events, _ = load_events(db)
    rows = replay(events, fake_embed([e.text for e in events]))
    assert (rows[2]["skeleton"], rows[2]["skeleton_reason"]) == (FRESH, "conflict")


def test_score_separates_wrong_session_from_missed_to_fresh() -> None:
    rows = [{"expected": "a"}, {"expected": "a"}, {"expected": "a"}, {"expected": FRESH}]
    result = score(rows, ["a", "b", FRESH, FRESH])
    assert result["accuracy"] == 0.5
    assert result["wrong_session"] == 0.333
    assert result["missed_to_fresh"] == 0.333
    assert (result["fresh_precision"], result["fresh_recall"]) == (0.5, 1.0)


def test_evaluate_reports_every_router(tmp_path: Path) -> None:
    db = _db(tmp_path / "e.sqlite", [_issue(f"e{i}", i % 3, "t") for i in range(9)], [])
    events, _ = load_events(db)
    report = evaluate(events, fake_embed([e.text for e in events]), calibrate=0.5)
    assert set(report["methods"]) == {"skeleton", "rolling", "frozen", "latest", "hybrid"}


def test_embedding_host_must_be_loopback(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="non-loopback"):
        ollama_embedder("bge-m3", "http://10.0.0.5:11434", tmp_path)


def test_a_pr_joins_the_known_issue_it_cites_and_branch_dates_make_no_lane(
    tmp_path: Path,
) -> None:
    branch: dict[str, object] = {
        "id": "e3",
        "type": "code.branch_switched",
        "payload": {"repo": "o/r", "branch": "2024-01-fix"},
    }
    db = _db(
        tmp_path / "k.sqlite",
        [
            _issue("e1", 785, "routing"),
            _issue("e2", 856, "refactor #9999 (fixes #785)", kind="pr"),
            branch,
            {
                "id": "e4",
                "type": "code.branch_switched",
                "payload": {"repo": "o/r", "branch": "x/785-r"},
            },
        ],
        [],
    )
    events, _ = load_events(db)
    assert [e.lane for e in events] == [
        "code:o/r#785",
        "code:o/r#785",
        "code:o/r@2024-01-fix",
        "code:o/r#785",
    ]


def test_unknown_skeleton_rows_are_skipped(tmp_path: Path) -> None:
    db = _db(tmp_path / "u.sqlite", [_issue("e1", 1, "a")], [])
    with sqlite3.connect(db) as conn:
        conn.execute("insert into state values ('me', 'skeleton/other', '{}', 1, '', '{}')")
        conn.execute(
            "insert into state values ('me', 'skeleton/links/x', '{\"kind\": 1}', 1, '', '{}')"
        )
    events, _ = load_events(db)
    assert len(events) == 1


def test_bad_flags_are_usage_errors(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        main(["--db", str(tmp_path / "none"), "--calibrate", "1"])
    with pytest.raises(SystemExit, match="ollama:<model>"):
        main(["--db", str(tmp_path / "none"), "--audit", "ollama"])


def test_cache_is_owner_only_even_if_it_existed(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text("{}")
    path.chmod(0o644)
    _write_private(path, {"k": [1.0]})
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text()) == {"k": [1.0]}
    assert [p.name for p in tmp_path.iterdir()] == ["c.json"]


def test_an_existing_cache_dir_keeps_its_mode(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    shared.chmod(0o755)
    ollama_embedder("bge-m3", "http://127.0.0.1:11434", shared)
    assert shared.stat().st_mode & 0o777 == 0o755
    fresh = tmp_path / "new"
    ollama_embedder("bge-m3", "http://127.0.0.1:11434", fresh)
    assert fresh.stat().st_mode & 0o777 == 0o700


def test_a_cache_dir_that_is_a_file_is_a_usage_error(tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_text("")
    with pytest.raises(SystemExit, match="not a directory"):
        ollama_embedder("bge-m3", "http://127.0.0.1:11434", path)
