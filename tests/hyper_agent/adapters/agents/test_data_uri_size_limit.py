"""Offline regression: data URIs cannot exceed the stored-file 20 MiB cap."""

import base64
import re
import tracemalloc
from urllib import parse

import pytest

from ppma.hyper_agent.adapters.agents._media import (
    MAX_INLINE_BYTES,
    resolve_attachments,
)
from ppma.hyper_agent.ports import AskRequest, Attachment, AttachmentError, TextShape


def _request(uri: str) -> AskRequest:
    return AskRequest(
        task="ingest.extract",
        instructions="i",
        question="q",
        shape=TextShape(),
        attachments=(Attachment("oversized-secret", "", uri=uri),),
    )


@pytest.mark.parametrize("encoded", ["base64", "percent"])
@pytest.mark.parametrize("extra", [0, 1])
def test_data_uri_cap_is_exact(encoded: str, extra: int) -> None:
    data = b"x" * (MAX_INLINE_BYTES + extra)
    if encoded == "base64":
        uri = "data:application/octet-stream;base64," + base64.b64encode(data).decode("ascii")
    else:
        uri = "data:application/octet-stream," + "x" * len(data)
    if extra:
        with pytest.raises(AttachmentError, match="inline limit") as info:
            resolve_attachments(_request(uri))
        assert "data:application" not in str(info.value)
        assert info.value.calls == 0
    else:
        resolved = resolve_attachments(_request(uri))
        assert resolved.attachments[0].data == data


def test_percent_encoded_oversized_data_uri_rejected() -> None:
    uri = "data:application/octet-stream," + "%00" * (MAX_INLINE_BYTES + 1)
    with pytest.raises(AttachmentError, match="inline limit") as info:
        resolve_attachments(_request(uri))
    assert info.value.calls == 0


def test_malformed_base64_remains_typed_and_unsent() -> None:
    with pytest.raises(AttachmentError, match="malformed") as info:
        resolve_attachments(_request("data:image/png;base64,not-valid-!!!"))
    assert info.value.calls == 0


def test_large_ascii_rejected_before_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    from ppma.hyper_agent.adapters.agents import _media

    monkeypatch.setattr(_media, "MAX_INLINE_BYTES", 8)

    def fail_decode(_value: str) -> bytes:
        raise AssertionError("oversize payload should fail before decoding")

    monkeypatch.setattr(parse, "unquote_to_bytes", fail_decode)
    with pytest.raises(AttachmentError, match="inline limit") as info:
        resolve_attachments(_request("data:,123456789"))
    assert info.value.calls == 0


def test_percent_input_even_with_invalid_escape_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ppma.hyper_agent.adapters.agents import _media

    monkeypatch.setattr(_media, "MAX_INLINE_BYTES", 8)

    def fail_decode(_value: str) -> bytes:
        raise AssertionError("oversize payload should fail before decoding")

    monkeypatch.setattr(parse, "unquote_to_bytes", fail_decode)
    with pytest.raises(AttachmentError, match="inline limit") as info:
        resolve_attachments(_request("data:," + "%" * 25))
    assert info.value.calls == 0


def test_nonascii_percent_input_rejected_with_bounded_decoding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """UTF-8 codepoints count by encoded bytes, not string length."""
    from ppma.hyper_agent.adapters.agents import _media

    monkeypatch.setattr(_media, "MAX_INLINE_BYTES", 8)

    original_decode = parse.unquote_to_bytes

    def bounded_decode(value: str) -> bytes:
        assert len(value) <= 64 * 1024
        return original_decode(value)

    monkeypatch.setattr(parse, "unquote_to_bytes", bounded_decode)
    uri = "data:," + "%" * 8 + "\U0001d11e" * 4
    with pytest.raises(AttachmentError, match="inline limit") as info:
        resolve_attachments(_request(uri))
    assert info.value.calls == 0


def test_raw_base64_input_rejected_before_normalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Thousands of whitespace bytes cannot force unbounded Base64 normalization."""
    from ppma.hyper_agent.adapters.agents import _media

    monkeypatch.setattr(_media, "MAX_INLINE_BYTES", 8)

    def fail_decode(_value: str, *, validate: bool = False) -> bytes:
        raise AssertionError("oversize Base64 should fail preflight")

    monkeypatch.setattr(base64, "b64decode", fail_decode)
    uri = "data:application/octet-stream;base64," + " " * 5000 + "WA=="
    with pytest.raises(AttachmentError, match="inline limit") as info:
        resolve_attachments(_request(uri))
    assert info.value.calls == 0


def test_valid_percent_triplets_fit_exactly(monkeypatch: pytest.MonkeyPatch) -> None:
    from ppma.hyper_agent.adapters.agents import _media

    monkeypatch.setattr(_media, "MAX_INLINE_BYTES", 8)
    resolved = resolve_attachments(_request("data:,%41%41%41%41%41%41%41%41"))
    assert resolved.attachments[0].data == b"A" * 8


def test_wrapped_base64_inside_cap_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Typical 76-column MIME wrapping must not be refused as oversized."""
    from ppma.hyper_agent.adapters.agents import _media

    monkeypatch.setattr(_media, "MAX_INLINE_BYTES", 76)
    raw = b"x" * 76
    wrapped = base64.encodebytes(raw).decode("ascii")
    resolved = resolve_attachments(_request("data:application/octet-stream;base64," + wrapped))
    assert resolved.attachments[0].data == raw


@pytest.mark.parametrize("whitespace", ["\t", "\x1c", "\xa0", "\u2003", "\u3000"])
def test_base64_whitespace_normalization_preserves_legacy_inputs(whitespace: str) -> None:
    resolved = resolve_attachments(_request("data:;base64,Q" + whitespace + "Q=="))
    assert resolved.attachments[0].data == b"A"


def test_base64_dense_whitespace_has_bounded_normalization_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alternating short tokens must not create tens of thousands of str objects."""
    from ppma.hyper_agent.adapters.agents import _media

    monkeypatch.setattr(_media, "MAX_INLINE_BYTES", 256 * 1024)
    raw = b"x" * (128 * 1024)
    encoded = base64.b64encode(raw).decode("ascii")
    spaced = " ".join(encoded[index : index + 2] for index in range(0, len(encoded), 2))
    tracemalloc.start()
    try:
        result = resolve_attachments(_request("data:;base64," + spaced))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert result.attachments[0].data == raw
    assert peak < 3 * 1024 * 1024


def test_percent_preflight_avoids_regex_match_churn(monkeypatch: pytest.MonkeyPatch) -> None:
    """A near-cap %XX payload should not construct a Match per escape."""
    from ppma.hyper_agent.adapters.agents import _media

    monkeypatch.setattr(_media, "MAX_INLINE_BYTES", 64 * 1024)

    def fail_finditer(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("percent preflight must not allocate regex matches")

    monkeypatch.setattr(re, "finditer", fail_finditer)
    uri = "data:," + "%41" * (64 * 1024)
    resolved = resolve_attachments(_request(uri))
    assert resolved.attachments[0].data == b"A" * (64 * 1024)


def test_percent_decoding_rejects_invalid_nonoverlapping_escapes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ppma.hyper_agent.adapters.agents import _media

    monkeypatch.setattr(_media, "MAX_INLINE_BYTES", 3)
    # The initial '%' is literal; only the second starts a valid escape.
    with pytest.raises(AttachmentError, match="inline limit") as info:
        resolve_attachments(_request("data:,%%41AB"))
    assert info.value.calls == 0


@pytest.mark.parametrize("boundary_offset", [64 * 1024 - 2, 64 * 1024 - 1])
def test_percent_triplets_survive_chunk_boundaries(
    monkeypatch: pytest.MonkeyPatch, boundary_offset: int
) -> None:
    from ppma.hyper_agent.adapters.agents import _media

    monkeypatch.setattr(_media, "MAX_INLINE_BYTES", 64 * 1024)
    suffix = "B" * (64 * 1024 - boundary_offset - 1)
    uri = "data:," + "A" * boundary_offset + "%41" + suffix
    result = resolve_attachments(_request(uri))
    assert result.attachments[0].data == b"A" * (boundary_offset + 1) + suffix.encode()


def test_percent_oversize_stops_at_bounded_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    from ppma.hyper_agent.adapters.agents import _media

    monkeypatch.setattr(_media, "MAX_INLINE_BYTES", 64 * 1024)
    original_decode = parse.unquote_to_bytes
    decoded_calls = 0

    def bounded_decode(value: str) -> bytes:
        nonlocal decoded_calls
        decoded_calls += 1
        assert len(value) <= 64 * 1024
        return original_decode(value)

    monkeypatch.setattr(parse, "unquote_to_bytes", bounded_decode)
    with pytest.raises(AttachmentError, match="inline limit") as info:
        # Invalid escapes fool the cheap lower bound, but not the bounded decoder.
        resolve_attachments(_request("data:," + "%G0" * (64 * 1024 // 2)))
    assert decoded_calls > 0
    assert info.value.calls == 0
