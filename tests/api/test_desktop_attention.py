"""The page's owner cards announced by the desktop app (#919): ``desktop/attention.js``.

Run with node; the ``/_local`` reads are a function the test hands in, so nothing listens and
nothing is shown.
"""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "desktop"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

CLEARED = [{"slot": "main", "kind": "claude_code", "cleared": ["health", "personal"]}]
NOT_CLEARED = [{"slot": "main", "kind": "claude_code", "cleared": []}]
REFUSAL = {"at": "2026-10-27T09:00:00+00:00", "engine": "claude-code", "missing": ["health"]}


def _reads(
    *,
    refused: int = 0,
    engines: list[dict[str, Any]] | None = None,
    missed: int = 0,
    imports: int = 0,
) -> dict[str, Any]:
    """What each /_local path answers (``None``: that read fails)."""
    return {
        "/_local/status?space=me": {"flow": {"refused": {"recent": [REFUSAL] * refused}}},
        "/_local/engines": CLEARED if engines is None else engines,
        "/_local/events/refusals": {"available": missed, "pending": 0},
        "/_local/imports": [
            {"import_id": f"imp{k}", "can_read_again": True, "file_name": f"f{k}.zip"}
            for k in range(imports)
        ],
    }


def _watch(seen: Path, looks: list[dict[str, Any] | None]) -> list[Any]:
    """Tick a watcher once per look (``None``: every read fails); the shown notices."""
    script = f"""
        const a = require({json.dumps(str(DESKTOP / "attention.js"))});
        const looks = {json.dumps(looks)};
        const shown = [];
        (async () => {{
          let k = 0;
          const w = a.watchAttention({{
            read: async (where) => {{
              const look = looks[k];
              if (look === null || look[where] === null) throw new Error("down");
              return look[where];
            }},
            announce: (notice) => shown.push(notice),
            seen: {json.dumps(str(seen))},
            timers: false,
          }});
          for (; k < looks.length; k += 1) {{ shown.push(`tick ${{k}}`); await w.tick(); }}
          console.log(JSON.stringify(shown));
        }})();
    """
    result = subprocess.run(
        ["node", "--input-type=commonjs"],
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return list(json.loads(result.stdout))


def _notices(shown: list[Any]) -> list[tuple[str, str]]:
    return [(n["itemId"], n["title"]) for n in shown if isinstance(n, dict)]


def _ticks(shown: list[Any]) -> list[int]:
    """The looks that showed a notice."""
    ticks: list[int] = []
    tick = -1
    for item in shown:
        if isinstance(item, str):
            tick = int(item.split()[1])
        else:
            ticks.append(tick)
    return ticks


def test_missed_app_events_make_one_banner_not_one_per_poll(tmp_path: Path) -> None:
    seen = tmp_path / "ppma-desktop" / "attention-seen.json"
    shown = _watch(seen, [_reads(), _reads(missed=3), _reads(missed=4), _reads(missed=5)])
    assert _notices(shown) == [("blocks:again", "Read missed app events again?")]
    assert _ticks(shown) == [1]
    assert stat.S_IMODE(seen.stat().st_mode) == 0o600
    assert stat.S_IMODE(seen.parent.stat().st_mode) == 0o700


def test_a_card_whose_count_grows_a_lot_is_announced_again(tmp_path: Path) -> None:
    seen = tmp_path / "seen.json"
    counts = [3, 9, 12, 13, 20, 26]
    shown = _watch(seen, [_reads(missed=n) for n in counts])
    # news again at twice the announced count and at least ten more: 13 after 3, 26 after 13
    assert _ticks(shown) == [0, 3, 5]


def test_imports_to_read_again_are_announced(tmp_path: Path) -> None:
    shown = _watch(tmp_path / "seen.json", [_reads(imports=2)])
    assert _notices(shown) == [("blocks:again", "Read these imports again?")]


def test_a_lost_clearance_says_ppma_stopped_and_hides_the_again_card(tmp_path: Path) -> None:
    """Section 3: PPMA refusing work because an engine is not cleared is one banner."""
    seen = tmp_path / "seen.json"
    stopped = _reads(refused=2, engines=NOT_CLEARED, missed=4)
    shown = _watch(
        seen, [_reads(), stopped, stopped, _reads(refused=3, engines=NOT_CLEARED, missed=9)]
    )
    assert _notices(shown) == [("blocks:blocked", "PPMA has stopped reading some of your things")]
    # the owner clears the engine: the refusals no longer apply, and the missed events card shows
    cleared = _reads(refused=3, engines=CLEARED, missed=9)
    assert _notices(_watch(seen, [cleared, cleared])) == [
        ("blocks:again", "Read missed app events again?")
    ]


def test_a_card_that_goes_away_is_news_when_it_comes_back(tmp_path: Path) -> None:
    seen = tmp_path / "seen.json"
    shown = _watch(seen, [_reads(missed=2), _reads(), _reads(missed=1)])
    assert len(_notices(shown)) == 2


def test_a_failed_read_is_no_card_going_away(tmp_path: Path) -> None:
    seen = tmp_path / "seen.json"
    broken = _reads(missed=2) | {"/_local/events/refusals": None}
    no_engines = _reads(refused=1, engines=NOT_CLEARED) | {"/_local/engines": None}
    shown = _watch(seen, [_reads(missed=2), None, broken, no_engines, _reads(missed=2)])
    assert _notices(shown) == [("blocks:again", "Read missed app events again?")]


def test_a_restart_announces_nothing_twice(tmp_path: Path) -> None:
    seen = tmp_path / "seen.json"
    assert len(_notices(_watch(seen, [_reads(missed=2)]))) == 1
    assert _notices(_watch(seen, [_reads(missed=2)])) == []
    seen.write_text("not json")
    assert len(_notices(_watch(seen, [_reads(missed=2)]))) == 1


def test_main_wires_the_watcher_and_the_page_opens_the_card() -> None:
    main = (DESKTOP / "main.js").read_text()
    assert 'require("./attention")' in main
    assert "attention = watchAttention({" in main
    assert "attention?.stop();" in main
    page = (ROOT / "src/ppma/api/gui_assets/js/main.js").read_text()
    assert 'id.startsWith("blocks:")' in page
    # the cards the banners open are the ones blocks.js draws
    blocks = (ROOT / "src/ppma/api/gui_assets/js/blocks.js").read_text()
    assert '"data-blocks": "blocked"' in blocks
    assert '"data-blocks": "again"' in blocks
