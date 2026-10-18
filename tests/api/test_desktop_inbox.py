"""PPMA's inbox announced by the desktop app (#629, ADR-0038 point 4): ``desktop/inbox.js``.

Run with node; the feed is a function the test hands in, so nothing listens and nothing is shown.
"""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

DESKTOP = Path(__file__).resolve().parents[2] / "desktop"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _node(script: str) -> Any:
    """Run ``script`` with ``i`` (inbox.js); return what it printed as JSON."""
    prelude = f"const i = require({json.dumps(str(DESKTOP / 'inbox.js'))});\n"
    result = subprocess.run(
        ["node", "--input-type=commonjs"],
        input=prelude + script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout.strip() else None


def _item(n: int, **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": f"01K{n:023d}",
        "kind": "notification",
        "title": f"Notice {n}",
        "body": f"body {n}",
        "status": "delivered",
        "severity": "info",
        "created_at": f"2026-10-18T10:00:{n:02d}+00:00",
    }
    return base | fields


def _watch(seen: Path, feeds: list[list[dict[str, Any]] | None]) -> Any:
    """Tick a watcher once per feed in ``feeds`` (``None``: the read failed); the shown notices."""
    return _node(
        f"""
        const feeds = {json.dumps(feeds)};
        const shown = [];
        (async () => {{
          let k = 0;
          const w = i.watchInbox({{
            read: async (space) => {{
              if (space !== "me") throw new Error(space);
              return feeds[k];
            }},
            announce: (notice) => shown.push(notice),
            seen: {json.dumps(str(seen))},
            timers: false,
          }});
          for (; k < feeds.length; k += 1) {{ shown.push(`tick ${{k}}`); await w.tick(); }}
          console.log(JSON.stringify(shown));
        }})();
        """
    )


def test_what_is_there_at_the_first_look_is_not_news(tmp_path: Path) -> None:
    seen = tmp_path / "ppma-desktop" / "inbox-seen.json"
    shown = _watch(seen, [[_item(1), _item(2)], [_item(1), _item(2), _item(3)]])
    assert shown[0] == "tick 0"
    assert shown[1] == "tick 1"
    assert [n["title"] for n in shown[2:]] == ["Notice 3"]
    assert shown[2]["itemId"] == _item(3)["id"]
    saved = json.loads(seen.read_text())
    assert saved == {"spaces": {"me": {"ids": [_item(n)["id"] for n in (1, 2, 3)]}}}
    assert stat.S_IMODE(seen.stat().st_mode) == 0o600
    assert stat.S_IMODE(seen.parent.stat().st_mode) == 0o700


def test_a_first_look_at_an_empty_feed_still_counts(tmp_path: Path) -> None:
    # OpenCode F1: a fresh install's first notice must be announced.
    seen = tmp_path / "inbox-seen.json"
    shown = _watch(seen, [None, [], [_item(1)]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == [
        "tick 0",
        "tick 1",
        "tick 2",
        "Notice 1",
    ]
    # Remembered across a restart too.
    seen.unlink()
    _watch(seen, [[]])
    shown = _watch(seen, [[_item(2)]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == ["tick 0", "Notice 2"]


def test_a_notice_listed_after_a_newer_item_is_still_news(tmp_path: Path) -> None:
    # OpenCode F4: a notice joins the feed once its app reports it delivered, which can be after
    # a newer item (a question is listed at once).
    seen = tmp_path / "inbox-seen.json"
    late = _item(2, title="Late notice")
    question = _item(3, kind="question", status="pending", title="Question")
    shown = _watch(seen, [[_item(1)], [_item(1), question], [_item(1), late, question]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == [
        "tick 0",
        "tick 1",
        "Question",
        "tick 2",
        "Late notice",
    ]


def test_an_item_that_leaves_and_comes_back_is_not_news_again(tmp_path: Path) -> None:
    # OpenCode F1 on #664: an empty read (PPMA starting) must not wipe what was seen.
    seen = tmp_path / "inbox-seen.json"
    shown = _watch(seen, [[_item(1)], [_item(1), _item(2)], [], [_item(1), _item(2)]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == [
        "tick 0",
        "tick 1",
        "Notice 2",
        "tick 2",
        "tick 3",
    ]


def test_a_feed_longer_than_the_cap_is_announced_once() -> None:
    # Codex P2 / OpenCode F1 on #667: every listed id is kept, only departed ones are capped.
    out = _node(
        """
        const many = Array.from({length: i.MAX_SEEN + 5}, (_, k) => ({
          id: `q${String(k).padStart(5, "0")}`, kind: "question", status: "pending",
          created_at: "2026-10-18T10:00:00+00:00", title: `Q${k}`,
        }));
        const first = i.freshItems(many, []);
        const second = i.freshItems(many, first.seen);
        const gone = i.freshItems([], second.seen);
        const old = Array.from({length: i.MAX_SEEN + 5}, (_, k) => `old${k}`);
        const capped = i.freshItems([], old);
        console.log(JSON.stringify([
          first.fresh.length, second.fresh.length, second.seen.length,
          gone.seen.length, capped.seen.length, capped.seen[0],
        ]));
        """
    )
    assert out == [1005, 0, 1005, 1000, 1000, "old5"]


def test_a_restart_announces_nothing_twice(tmp_path: Path) -> None:
    seen = tmp_path / "inbox-seen.json"
    _watch(seen, [[_item(1)], [_item(1), _item(2)]])
    # A new process (the app restarted): item 2 is not news again, item 3 is.
    shown = _watch(seen, [[_item(1), _item(2)], [_item(1), _item(2), _item(3)]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == [
        "tick 0",
        "tick 1",
        "Notice 3",
    ]


def test_a_failed_read_marks_nothing_seen(tmp_path: Path) -> None:
    seen = tmp_path / "inbox-seen.json"
    shown = _watch(seen, [[_item(1)], None, [_item(1), _item(2)]])
    assert [n if isinstance(n, str) else n["title"] for n in shown] == [
        "tick 0",
        "tick 1",
        "tick 2",
        "Notice 2",
    ]


def test_only_open_questions_and_delivered_notices_are_announced(tmp_path: Path) -> None:
    seen = tmp_path / "inbox-seen.json"
    later = [
        _item(2, kind="question", status="pending", title="Move the run?"),
        _item(3, kind="question", status="answered"),
        _item(4, kind="question", status="expired"),
        _item(5, kind="brief", title="Weekly brief"),
        _item(6, severity="warning", title="Sleep is short"),
    ]
    shown = _watch(seen, [[_item(1)], [_item(1), *later]])
    notices = shown[2:]
    assert [n["title"] for n in notices] == ["Move the run?", "Weekly brief", "Sleep is short"]
    question, brief, warning = notices
    # A question's notification only points at the feed, which owns the one answer.
    assert question["kind"] == "question"
    assert question["subtitle"] == "Answer in PPMA"
    assert "choices" not in question
    assert "options" not in question
    assert brief["kind"] == "update"
    assert warning["kind"] == "attention"


def test_a_notice_another_app_shows_itself_is_not_announced_again(tmp_path: Path) -> None:
    """#738: the feed lists a ``ui.notify`` to ``code`` too, and ``code`` already shows it as a
    PPMA notification (``/v1/notify``), so the feed's copy is not announced a second time."""
    seen = tmp_path / "inbox-seen.json"
    later = [
        _item(2, title="From code", app="code"),
        _item(3, title="From PPMA", app="inbox"),
        _item(4, title="From the suite", app="megaentrance"),
        _item(5, title="No app named"),
    ]
    shown = _watch(seen, [[_item(1)], [_item(1), *later]])
    assert [n["title"] for n in shown[2:]] == ["From PPMA", "From the suite", "No app named"]


def test_many_new_items_at_once_are_summed_up(tmp_path: Path) -> None:
    seen = tmp_path / "inbox-seen.json"
    many = [_item(n) for n in range(2, 12)]
    shown = _watch(seen, [[_item(1)], [_item(1), *many]])
    notices = shown[2:]
    assert len(notices) == 3
    assert notices[0]["title"] == "8 more in PPMA"
    assert notices[0]["itemId"] is None
    assert [n["title"] for n in notices[1:]] == ["Notice 10", "Notice 11"]


def test_same_second_items_follow_the_feeds_order_and_bad_files_are_ignored(
    tmp_path: Path,
) -> None:
    seen = tmp_path / "inbox-seen.json"
    seen.write_text("not json")
    at = "2026-10-18T10:00:00+00:00"
    a = _item(1, created_at=at, id="01KA", title="A")
    b = _item(2, created_at=at, id="01KB", title="B")
    c = _item(3, created_at=at, id="01KC", title="C")
    shown = _watch(seen, [[a], [c, b, a]])
    assert [n["title"] for n in shown[2:]] == ["B", "C"]


def test_main_wires_the_feed_reader_and_opens_the_item() -> None:
    main = (DESKTOP / "main.js").read_text()
    assert 'require("./inbox")' in main
    assert "/_local/feed" in main
    assert "ppma:open-item" in main
    assert "did-finish-load" in main
    preload = (DESKTOP / "preload.js").read_text()
    assert "onOpenItem" in preload
