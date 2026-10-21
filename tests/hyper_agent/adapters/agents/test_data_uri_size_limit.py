"""Offline regression: data URIs cannot exceed the stored-file 20 MiB cap."""

import base64

import pytest

from ppma.hyper_agent.adapters.agents._media import MAX_INLINE_BYTES, resolve_attachments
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

    monkeypatch.setattr(_media.urllib.parse, "unquote_to_bytes", fail_decode)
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

    monkeypatch.setattr(_media.urllib.parse, "unquote_to_bytes", fail_decode)
    with pytest.raises(AttachmentError, match="inline limit") as info:
        resolve_attachments(_request("data:," + "%" * 25))
    assert info.value.calls == 0
