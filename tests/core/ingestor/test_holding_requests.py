"""Short owner references renew claims only for unambiguous reported work."""

from dataclasses import replace

import pytest

from ppma.core.ingestor.holding import apply_holding
from ppma.core.surface import holding
from ppma.core.surface.entry import Entries, Origin
from ppma.core.surface.primitives import set_holder
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from tests.core.surface.helpers import T0, add, core_actor


@pytest.mark.parametrize(
    ("text", "works", "expected"),
    [
        ("Please retry #7", ("code://github/acme/app/issues/7",), 1),
        ("Please retry #70", ("code://github/acme/app/issues/7",), 0),
        ("Use #7f7f7f", ("code://github/acme/app/issues/7",), 0),
        ("Explain C#7", ("code://github/acme/app/issues/7",), 0),
        ("Explain F#7", ("code://github/acme/app/issues/7",), 0),
        ("Explain issue#7", ("code://github/acme/app/issues/7",), 0),
        ("Explain ##7", ("code://github/acme/app/issues/7",), 0),
        ("请重试#7这个任务", ("code://github/acme/app/issues/7",), 1),
        (
            "Please retry #7",
            ("code://github/acme/app/issues/7", "code://github/acme/other/issues/7"),
            0,
        ),
    ],
)
def test_numbered_handover_requires_one_exact_reported_item(
    text: str,
    works: tuple[str, ...],
    expected: int,
) -> None:
    entries: Entries = {}
    actor = core_actor()
    for index, work in enumerate(works):
        entry = add(
            entries,
            replace(actor, source_app="code", core=False),
            entry_id=f"c{index}",
            category="commitment",
            text="A work item",
            data={"work": work},
            origin=Origin.APP,
            source_app="code",
        )
        hold = holding.apply_report(
            None,
            work=work,
            holder="none",
            strength="hard",
            who=None,
            offered=False,
            until=None,
            since=None,
            causation_id=None,
            event_id="report",
            now=T0,
        )
        set_holder(entries, actor, entry.entry_id, hold)
    message = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="user.request",
        space="me",
        source=Source(app="inbox", app_version="1"),
        occurred_at=T0,
        payload={"text": text},
    )
    lines = apply_holding(
        entries,
        (message,),
        lambda _: actor,
        lambda m: replace(actor, event_id=m.id),
        ids=new_ulid,
        now=T0,
    )
    assert len(lines) == expected
    assert (
        sum(entry.hold.handover is not None for entry in entries.values() if entry.hold) == expected
    )
