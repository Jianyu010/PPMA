"""``dispatch_work``: the exact Worker key a dispatch's bound entries give (ADR-0041, #914)."""

from ppma.core.surface.entry import Claim, Entry
from ppma.core.workers.bound import dispatch_work
from tests.core.commander.helpers import entry

ISSUE = "code://github/acme/app/issues/7"
OTHER = "code://github/acme/app/issues/8"


def _commitment(entry_id: str, work: str | None = None, *, retired: bool = False) -> Entry:
    item = entry(entry_id, "Fix the login bug", category="commitment", retired=retired)
    data = {"work": work} if work is not None else {}
    return item.model_copy(update={"claim": Claim(text="Fix the login bug", data=data)})


def _goal(entry_id: str) -> Entry:
    return entry(entry_id, "Run 20 km a week", category="goal")


def _entries(*items: Entry) -> dict[str, Entry]:
    return {item.entry_id: item for item in items}


def test_a_commitment_with_a_work_uri_gives_the_uri() -> None:
    entries = _entries(_commitment("c1", ISSUE), entry("s1"))
    assert dispatch_work(entries, ("c1", "s1")) == ISSUE


def test_the_uri_wins_over_a_bound_goal() -> None:
    entries = _entries(_commitment("c1", f" {ISSUE} "), _goal("g1"))
    assert dispatch_work(entries, ("g1", "c1")) == ISSUE


def test_two_commitments_on_the_same_uri_are_one_work() -> None:
    entries = _entries(_commitment("c1", ISSUE), _commitment("c2", ISSUE))
    assert dispatch_work(entries, ("c1", "c2")) == ISSUE


def test_two_work_uris_give_no_key() -> None:
    entries = _entries(_commitment("c1", ISSUE), _commitment("c2", OTHER))
    assert dispatch_work(entries, ("c1", "c2")) is None


def test_one_goal_gives_its_entry_key() -> None:
    entries = _entries(_goal("g1"), entry("s1"))
    assert dispatch_work(entries, ("g1", "s1", "g1")) == "entry:g1"


def test_one_commitment_without_a_uri_gives_its_entry_key() -> None:
    entries = _entries(_commitment("c1"))
    assert dispatch_work(entries, ("c1",)) == "entry:c1"
    unusable = _entries(_commitment("c1", "not a uri"))
    assert dispatch_work(unusable, ("c1",)) == "entry:c1"


def test_two_candidate_entries_give_no_key() -> None:
    entries = _entries(_goal("g1"), _commitment("c1"))
    assert dispatch_work(entries, ("g1", "c1")) is None


def test_nothing_bound_retired_or_unknown_gives_no_key() -> None:
    entries = _entries(entry("s1"), _commitment("c1", ISSUE, retired=True))
    assert dispatch_work(entries, ()) is None
    assert dispatch_work(entries, ("s1",)) is None
    assert dispatch_work(entries, ("c1", "ghost")) is None
