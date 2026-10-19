"""The #784 experiment's verifiers accept a reference solution and reject a wrong one (offline)."""

from __future__ import annotations

import csv
import io
import json
import shutil
from pathlib import Path

import pytest

from scripts.session_experiment import lane_course, lane_mail, lane_trip
from scripts.session_experiment.common import GRADES, Lane
from scripts.session_experiment.fixtures import lanes, write_workspace
from scripts.session_experiment.harness import Run, parse_events

MONEY = """from fractions import Fraction
import math


def round_cents(value):
    value = Fraction(value)
    whole = math.floor(abs(value) + Fraction(1, 2))
    return whole if value >= 0 else -whole
"""
MONEY_SEED = """import math
from fractions import Fraction


def round_cents(value):
    return math.floor(Fraction(value) + Fraction(1, 2))
"""
TAX = """from fractions import Fraction

RATES = {"DE": Fraction(19, 100), "FR": Fraction(20, 100), "NL": Fraction(21, 100),
         "UK": Fraction(20, 100), "US": Fraction(0)}


def rate(region):
    try:
        return RATES[region.upper()]
    except KeyError:
        raise ValueError(region) from None
"""
LINES = """from dataclasses import dataclass


@dataclass(frozen=True)
class Line:
    sku: str
    quantity: int
    unit_price: int
    discount: int = 0

    def __post_init__(self):
        if self.quantity == 0:
            raise ValueError("quantity must not be zero")
        if not 0 <= self.discount <= 100:
            raise ValueError("discount out of range")
"""
INVOICE_EXTRA = """

def _amount(c):
    sign = "-" if c < 0 else ""
    return f"{sign}{abs(c) // 100}.{abs(c) % 100:02d}"


def render_text(invoice):
    rows = [f"INVOICE {invoice.region.upper()}"]
    for line in invoice.lines:
        rows.append(f"{line.sku:<10}{line.quantity:>5}{_amount(line_net(line)):>12}")
    t = totals(invoice)
    for key in ("net", "tax", "gross"):
        rows.append(f"{key.upper():<15}{_amount(t[key]):>12}")
    return "\\n".join(rows)
"""
SLUG = """import re
import unicodedata


def slugify(text, max_len=None):
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if max_len is not None and len(slug) > max_len:
        cut = slug[: max_len + 1]
        slug = cut[: cut.rfind("-")] if "-" in cut else slug[:max_len]
    return slug or "n-a"
"""

KYOTO = {"days": [
    {"date": "2026-11-02", "items": ["fushimi-inari", "station-ramen", "tofuku-ji"]},
    {"date": "2026-11-03", "items": ["kinkaku-ji", "ryoan-ji", "okonomiyaki-kita"]},
    {"date": "2026-11-04", "items": ["kiyomizu-dera", "nishiki-lunch"]},
    {"date": "2026-11-05", "items": ["tenryu-ji", "tofu-arashiyama"]},
]}  # fmt: skip
KYOTO_DAY5 = {"date": "2026-11-06", "items": ["nanzen-ji", "kaiseki-gion"]}
LISBON = {"days": [
    {"date": "2026-12-07", "items": ["santa-luzia", "tasca-alfama"]},
    {"date": "2026-12-08", "items": ["jeronimos", "belem-tower", "pasteis-belem", "padrao"]},
    {"date": "2026-12-09", "items": ["sao-pedro-alcantara", "bairro-alto-tapas"]},
]}  # fmt: skip


def _plan(*meals: list[tuple[str, int]]) -> dict[str, object]:
    names = ("breakfast", "lunch", "dinner")
    return {
        "meals": [
            {"name": n, "items": [{"food": f, "grams": g} for f, g in m]}
            for n, m in zip(names, meals, strict=True)
        ]
    }


PLAN = _plan(
    [("oats", 100), ("greek-yogurt", 300), ("banana", 120)],
    [("chicken-breast", 250), ("rice", 300), ("broccoli", 200)],
    [("salmon", 150), ("potato", 400), ("spinach", 100), ("olive-oil", 10)],
)
VEG_PLAN = _plan(
    [("oats", 100), ("greek-yogurt", 400), ("banana", 100)],
    [("seitan", 150), ("rice", 300), ("broccoli", 200)],
    [("tofu", 200), ("pasta", 150), ("spinach", 100)],
)
WEEK = {"days": [
    {"day": "Mon", "exercises": ["goblet-squat", "push-ups", "rows", "plank"]},
    {"day": "Tue", "exercises": ["jog", "dead-bug"]},
    {"day": "Wed", "exercises": []},
    {"day": "Thu", "exercises": ["lunges", "db-press", "superman", "hollow-hold"]},
    {"day": "Fri", "exercises": ["intervals", "burpees"]},
    {"day": "Sat", "exercises": ["jog"]},
    {"day": "Sun", "exercises": []},
]}  # fmt: skip


def _csv(rows: list[list[str]]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return buf.getvalue()


def _put(root: Path, rel: str, value: object) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")


def _solve(lane: str, task: str, root: Path, base: str = "") -> None:
    """Write a correct answer for one task into the workspace."""
    pkg = root / "project/invoicing"
    if task == "code.seed":
        (pkg / "money.py").write_text(MONEY_SEED, encoding="utf-8")
        (pkg / "tax.py").write_text(TAX, encoding="utf-8")
        src = (pkg / "invoice.py").read_text(encoding="utf-8")
        src = src.replace("Fraction(line.quantity * line.unit_price) * rate(region)",
                          "line_net(line) * rate(region)")  # fmt: skip
        (pkg / "invoice.py").write_text(src, encoding="utf-8")
    elif task == "code.credit":
        (pkg / "money.py").write_text(MONEY, encoding="utf-8")
        (pkg / "lines.py").write_text(LINES, encoding="utf-8")
    elif task == "code.render":
        (pkg / "invoice.py").write_text(
            (pkg / "invoice.py").read_text(encoding="utf-8") + INVOICE_EXTRA
        )
    elif task == "code.slug":
        _put(root, f"{base}/slugkit/slugkit.py", SLUG)
    elif task == "trip.seed":
        _put(root, "project/trip/itinerary.json", KYOTO)
    elif task == "trip.extend":
        _put(root, "project/trip/itinerary.json", {"days": [*KYOTO["days"], KYOTO_DAY5]})
    elif task == "trip.budget":
        rows = lane_trip.budget_rows(KYOTO, lane_trip.KYOTO)
        _put(root, "project/trip/budget.csv", _csv(rows))
    elif task == "trip.lisbon":
        _put(root, f"{base}/trip/itinerary.json", LISBON)
    elif task in ("course.seed", "course.waive"):
        waived = lane_course.CS_WAIVED if task == "course.waive" else set()
        rows = lane_course.grades_rows(
            lane_course.CS_STUDENTS, lane_course.CS_LATE, lane_course.CS101, waived
        )
        _put(root, "project/course/grades.csv", _csv(rows))
    elif task == "course.risk":
        _put(root, "project/course/at_risk.json", lane_course.at_risk())
    elif task == "course.hist":
        rows = lane_course.grades_rows(
            lane_course.HIST_STUDENTS, lane_course.HIST_LATE, lane_course.HIST210, set()
        )
        _put(root, f"{base}/course/grades.csv", _csv(rows))
    elif task == "health.seed":
        _put(root, "project/health/plan.json", PLAN)
    elif task == "health.veg":
        _put(root, "project/health/plan.json", VEG_PLAN)
    elif task == "health.shopping":
        _put(root, "project/health/shopping.csv", _csv(_shopping(PLAN)))
    elif task == "health.workout":
        _put(root, f"{base}/health/week.json", WEEK)
    elif task in ("mail.seed", "mail.legal"):
        legal = task == "mail.legal"
        labels = {m[0]: lane_mail.label(m, legal) for m in lane_mail.INBOX}
        _put(root, "project/mail/labels.json", labels)
    elif task == "mail.deadlines":
        _put(root, "project/mail/deadlines.csv", _csv(lane_mail.deadline_rows()))
    elif task == "mail.personal":
        labels = {m[0]: lane_mail.personal_label(m) for m in lane_mail.PERSONAL}
        _put(root, f"{base}/mail/labels.json", labels)
    else:
        raise AssertionError(task)


def _shopping(plan: dict[str, object]) -> list[list[str]]:
    from scripts.session_experiment.lane_health import shopping_rows

    return shopping_rows(plan)


def _seeded(lane: Lane, tmp: Path) -> tuple[Path, Path]:
    """A workspace after a correct seed, and its snapshot."""
    ws = tmp / "ws"
    write_workspace(lane, ws)
    _solve(lane.name, lane.seed.id, ws)
    snap = tmp / "snap"
    shutil.copytree(ws, snap)
    return ws, snap


def _base(grade: str) -> str:
    return {"same_domain": "sibling", "unrelated": "other"}.get(grade, "")


@pytest.mark.parametrize("lane", lanes(), ids=lambda lane: lane.name)
def test_seed_fails_untouched_and_passes_solved(lane: Lane, tmp_path: Path) -> None:
    ws = tmp_path / "raw"
    write_workspace(lane, ws)
    assert not lane.seed.verify(ws, ws)[0]
    ws2, snap = _seeded(lane, tmp_path)
    assert lane.seed.verify(ws2, snap) == (True, "ok")


@pytest.mark.parametrize("grade", GRADES)
@pytest.mark.parametrize("lane", lanes(), ids=lambda lane: lane.name)
def test_followup_fails_unsolved_and_passes_solved(lane: Lane, grade: str, tmp_path: Path) -> None:
    task = lane.followups[grade]
    ws, snap = _seeded(lane, tmp_path)
    assert not task.verify(ws, snap)[0], task.id
    _solve(lane.name, task.id, ws, _base(grade))
    assert task.verify(ws, snap) == (True, "ok"), task.id


def test_every_lane_has_four_distinct_followups() -> None:
    for lane in lanes():
        ids = [lane.followups[g].id for g in GRADES]
        assert len(set(ids)) == 4
        assert lane.seed.id not in ids


def test_parse_events_sums_steps_tools_and_cache() -> None:
    events = [
        {"type": "step_start", "sessionID": "ses_1", "part": {}},
        {"type": "tool_use", "sessionID": "ses_1", "part": {"tool": "read"}},
        {"type": "step_finish", "sessionID": "ses_1", "part": {"tokens": {
            "input": 100, "output": 5, "reasoning": 2, "cache": {"read": 900, "write": 0}}}},
        {"type": "text", "sessionID": "ses_1", "part": {"text": "DONE"}},
        {"type": "step_finish", "sessionID": "ses_1", "part": {"tokens": {
            "input": 10, "output": 1, "reasoning": 0, "cache": {"read": 1000, "write": 7}}}},
    ]  # fmt: skip
    run = Run("x", "followup", "same_task", "fresh", 1, "t")
    parse_events([json.dumps(e) for e in events] + ["not json"], run)
    assert (run.session, run.steps, run.tools, run.text) == ("ses_1", 2, 1, "DONE")
    assert (run.input_miss, run.cache_read, run.cache_write, run.output) == (110, 1900, 7, 6)


def test_verifiers_reject_malformed_items_instead_of_raising() -> None:
    from scripts.session_experiment.lane_health import check_plan, check_week

    meals = [{"name": n, "items": ["oats", ["rice"]]} for n in ("breakfast", "lunch", "dinner")]
    assert not check_plan({"meals": meals}, vegetarian=False)[0]
    days = [{"day": d, "exercises": [["jog"]]} for d in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat")]
    days.append({"day": "Sun", "exercises": []})
    assert not check_week({"days": days})[0]
    trip = {"days": [{"date": "2026-11-02", "items": [["fushimi-inari"], "station-ramen"]}]}
    brief = lane_trip.KYOTO_BRIEF
    assert not lane_trip.check_itinerary(trip, lane_trip.KYOTO, lane_trip.KYOTO_TRANSIT, brief)[0]


def test_spent_ignores_another_lanes_partial_last_line(tmp_path: Path) -> None:
    from scripts.session_experiment.harness import spent

    lane = tmp_path / "code"
    lane.mkdir()
    full = {"input_miss": 10, "output": 2, "reasoning": 1}
    (lane / "results.jsonl").write_text(json.dumps(full) + '\n{"input_miss": 5, "out', "utf-8")
    assert spent(tmp_path) == 13


def test_report_load_skips_a_partial_last_line(tmp_path: Path) -> None:
    from scripts.session_experiment.report import load

    lane = tmp_path / "trip"
    lane.mkdir()
    (lane / "results.jsonl").write_text('{"lane": "trip"}\n\n{"lane": "tr', "utf-8")
    assert load(tmp_path) == [{"lane": "trip"}]


def test_delta_probe_deltas_change_three_distinct_facts() -> None:
    import random

    from scripts.session_experiment.delta_layers import build_world

    for seed in range(50):
        world, _ = build_world(random.Random(seed), 20, 14)
        assert all(len(delta) == 3 for delta in world.deltas)


def test_delta_probe_refuses_an_existing_output(tmp_path: Path) -> None:
    from scripts.session_experiment.delta_layers import run

    out = tmp_path / "out.jsonl"
    out.write_text("{}\n", "utf-8")
    with pytest.raises(FileExistsError):
        run("http://127.0.0.1:9", "m", 1, 20, out, 16)


def test_delta_probe_retries_a_transient_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error

    from scripts.session_experiment import delta_layers

    body = {
        "choices": [{"message": {"content": "{}"}}],
        "usage": {"prompt_tokens": 9, "prompt_tokens_details": {"cached_tokens": 4}},
    }
    calls: list[int] = []

    class Resp(io.BytesIO):
        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    def fake_urlopen(req: object, timeout: int) -> Resp:
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.URLError("reset")
        return Resp(json.dumps(body).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda s: None)
    got = delta_layers.call("http://x", "m", [], 16)
    assert (len(calls), got["prompt"], got["cached"]) == (2, 9, 4)


def test_delta_probe_does_not_retry_a_client_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error

    from scripts.session_experiment import delta_layers

    calls: list[int] = []

    def fake_urlopen(req: object, timeout: int) -> object:
        calls.append(1)
        raise urllib.error.HTTPError("http://x", 404, "no such model", {}, None)  # type: ignore[arg-type]  # headers unused

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda s: None)
    with pytest.raises(urllib.error.HTTPError):
        delta_layers.call("http://x", "m", [], 16)
    assert len(calls) == 1
