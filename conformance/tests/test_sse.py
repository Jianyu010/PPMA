"""Unit tests for the SSE parser (docs/contract.md §8)."""

from ppma_conformance.sse import SseEvent, parse_sse


def _parse(lines: list[str]) -> list[SseEvent]:
    return list(parse_sse(lines))


def test_dispatches_on_blank_line() -> None:
    events = _parse(["id: 1", "event: event", "data: {}", "", "data: x", ""])
    assert events == [
        SseEvent(id="1", event="event", data="{}"),
        SseEvent(id=None, event=None, data="x"),
    ]


def test_joins_multiline_data() -> None:
    events = _parse(["data: a", "data: b", "", "data: c", ""])
    assert events == [
        SseEvent(id=None, event=None, data="a\nb"),
        SseEvent(id=None, event=None, data="c"),
    ]


def test_ignores_comments() -> None:
    events = _parse([": a comment", "data: {}", ""])
    assert events == [SseEvent(id=None, event=None, data="{}")]


def test_colon_in_value_is_preserved() -> None:
    events = _parse(["data: a:b", ""])
    assert events == [SseEvent(id=None, event=None, data="a:b")]


def test_ignores_unknown_fields() -> None:
    events = _parse(["retry: 1000", "data: {}", ""])
    assert events == [SseEvent(id=None, event=None, data="{}")]


def test_no_trailing_blank_line_still_flushes() -> None:
    events = _parse(["data: x"])
    assert events == [SseEvent(id=None, event=None, data="x")]


def test_empty_input_yields_nothing() -> None:
    assert _parse([]) == []


def test_id_and_event_without_data() -> None:
    events = _parse(["id: 42", ""])
    assert events == [SseEvent(id="42", event=None, data="")]


def test_crlf_lines() -> None:
    events = _parse(["data: x\r\n", "\r\n"])
    assert events == [SseEvent(id=None, event=None, data="x")]
