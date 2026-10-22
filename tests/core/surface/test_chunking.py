"""Batch intake chunking: whole days, never a cut event, stable time order (spec §6.5)."""

import json
from datetime import UTC, datetime, timedelta

from ppma.core.surface.chunking import chunk, render_event
from ppma_contracts.envelope import Kind, Message, ResourceRef, Source

DAY0 = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)


def _ulid(n: int) -> str:
    return f"01ARZ3NDEKTSV4RRFFQ69G5F{n:02d}"


def msg(n: int, *, hours: float = 0.0, text: str = "x") -> Message:
    return Message(
        id=_ulid(n),
        kind=Kind.EVENT,
        type="diet.meal_logged",
        space="u",
        source=Source(app="diet", app_version="1"),
        occurred_at=DAY0 + timedelta(hours=hours),
        payload={"text": text},
        resources=[ResourceRef(uri="diet://meal/1", mime_type="text/plain", title="meal")],
    )


def test_render_event_is_the_json_of_the_identifying_fields_and_content() -> None:
    rendered = json.loads(render_event(msg(1, text="pasta")))
    assert rendered == {
        "id": _ulid(1),
        "type": "diet.meal_logged",
        "source": "diet",
        "occurred_at": "2026-09-01T08:00:00+00:00",
        "payload": {"text": "pasta"},
        "resources": [{"uri": "diet://meal/1", "mime_type": "text/plain", "title": "meal"}],
    }


def test_small_batches_form_one_chunk_in_time_order() -> None:
    messages = [msg(3, hours=50), msg(1, hours=0), msg(2, hours=25)]
    chunks = chunk(messages)
    assert [[m.id for m in c] for c in chunks] == [[_ulid(1), _ulid(2), _ulid(3)]]


def test_whole_days_are_packed_while_they_fit() -> None:
    days = [[msg(1, hours=0), msg(2, hours=1)], [msg(3, hours=24)], [msg(4, hours=48)]]
    sizes = [sum(len(render_event(m)) + 1 for m in day) for day in days]
    target = sizes[0] + sizes[1]  # two days fit, the third does not
    chunks = chunk([m for day in days for m in day], target_chars=target)
    assert [[m.id for m in c] for c in chunks] == [[_ulid(1), _ulid(2), _ulid(3)], [_ulid(4)]]
    chunks = chunk([m for day in days for m in day], target_chars=target - 1)
    assert [[m.id for m in c] for c in chunks] == [[_ulid(1), _ulid(2)], [_ulid(3), _ulid(4)]]


def test_a_day_is_split_only_when_it_alone_exceeds_the_target_and_never_cuts_an_event() -> None:
    day = [msg(n, hours=n) for n in range(1, 6)]
    one = len(render_event(day[0])) + 1
    chunks = chunk(day, target_chars=2 * one)
    assert [[m.id for m in c] for c in chunks] == [
        [_ulid(1), _ulid(2)],
        [_ulid(3), _ulid(4)],
        [_ulid(5)],
    ]
    next_day = msg(6, hours=24)
    chunks = chunk([*day, next_day], target_chars=2 * one)
    assert [m.id for m in chunks[-1]] == [_ulid(5), _ulid(6)]  # the next day joins the remainder


def test_an_oversized_event_is_its_own_chunk() -> None:
    big = msg(2, hours=1, text="y" * 500)
    messages = [msg(1, hours=0), big, msg(3, hours=2), msg(4, hours=3)]
    small = len(render_event(messages[0])) + 1
    chunks = chunk(messages, target_chars=3 * small)
    assert [[m.id for m in c] for c in chunks] == [[_ulid(1)], [_ulid(2)], [_ulid(3), _ulid(4)]]


def test_the_order_is_by_time_then_id_whatever_the_input_order() -> None:
    a, b, c = msg(1, hours=0), msg(2, hours=0), msg(3, hours=0)
    assert chunk([c, a, b]) == chunk([b, c, a]) == [[a, b, c]]
    assert chunk([]) == []


def test_render_event_names_an_inline_resource_without_its_bytes() -> None:
    """#370: an import chunk shows a ``data:`` resource by type and size; the bytes are the
    attachment's, never prompt text."""
    message = msg(1).model_copy(
        update={
            "resources": [
                ResourceRef(uri="data:image/png;base64,iVBORw0KGgo=", title="p.png"),
                ResourceRef(uri="data:,hello%20world"),
            ]
        }
    )
    rendered = json.loads(render_event(message))
    assert rendered["resources"] == [
        {"uri": "data:image/png (8 bytes, attached)", "mime_type": None, "title": "p.png"},
        {"uri": "data:text/plain (11 bytes, attached)", "mime_type": None, "title": None},
    ]


def test_an_ask_that_sends_no_bytes_says_so() -> None:
    """#601: jurisdiction shows the event but carries no attachment; the marker must not claim
    the picture came with the request."""
    message = msg(1).model_copy(
        update={"resources": [ResourceRef(uri="data:image/png;base64,iVBORw0KGgo=")]}
    )
    rendered = json.loads(render_event(message, attached=False))
    assert rendered["resources"][0]["uri"] == "data:image/png (8 bytes, not attached)"


def test_inline_attachment_bytes_count_toward_the_chunk_target() -> None:
    """#372 review: the CHUNK text names a ``data:`` resource briefly, but its bytes still travel
    with the chunk's ask, so they count toward the size target (as they did before #370)."""
    photo = "data:image/jpeg;base64," + "A" * 40_000

    def with_photo(n: int) -> Message:
        return msg(n, hours=n).model_copy(
            update={"resources": [ResourceRef(uri=photo, mime_type="image/jpeg")]}
        )

    chunks = chunk([with_photo(1), with_photo(2)], target_chars=60_000)
    assert [len(c) for c in chunks] == [1, 1]


def test_inline_resources_in_the_payload_count_toward_the_chunk_target_too() -> None:
    """#372 review: a ``user.request`` carries its resources in the payload; the bytes travel
    with the ask, so they weigh the same as envelope resources."""
    photo = "data:image/jpeg;base64," + "A" * 40_000

    def with_photo(n: int) -> Message:
        return msg(n, hours=n).model_copy(update={"payload": {"resources": [{"uri": photo}]}})

    chunks = chunk([with_photo(1), with_photo(2)], target_chars=60_000)
    assert [len(c) for c in chunks] == [1, 1]
