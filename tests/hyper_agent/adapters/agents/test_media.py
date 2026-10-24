"""Tests for ``ppma.hyper_agent.adapters.agents._media``: media class and ``data:`` URIs."""

import base64

import pytest

from ppma.hyper_agent.adapters.agents._media import (
    MAX_INLINE_BYTES,
    media_class,
    media_classes,
    resolve_attachments,
)
from ppma.hyper_agent.ports import (
    AskRequest,
    Attachment,
    AttachmentError,
    PermanentInferenceError,
    TextShape,
)

PNG = b"\x89PNG\r\n\x1a\n"
SECRET = "top-secret payload"


def _request(*attachments: Attachment) -> AskRequest:
    return AskRequest(
        task="ingest.extract",
        instructions="i",
        question="q",
        shape=TextShape(),
        attachments=attachments,
    )


def _b64(data: bytes, mime: str = "image/png") -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


# ---------------------------------------------------------------- media_class


def test_media_class_is_none_without_attachments() -> None:
    assert media_class(_request()) is None


def test_media_class_text_for_text_only_attachments() -> None:
    request = _request(
        Attachment("a.txt", "text/plain", data=b"x"),
        Attachment("b.json", "application/json; charset=utf-8", data=b"{}"),
    )
    assert media_class(request) == "text"


def test_media_class_pdf_outranks_text_and_image_outranks_pdf() -> None:
    pdf = Attachment("d.pdf", "application/pdf", uri="file:///tmp/d.pdf")
    text = Attachment("a.txt", "text/plain", data=b"x")
    assert media_class(_request(text, pdf)) == "pdf"
    image = Attachment("s.jpg", "IMAGE/JPEG", data=b"j")
    assert media_class(_request(text, pdf, image)) == "image"


def test_media_class_reads_the_data_uri_when_the_attachment_names_no_type() -> None:
    assert media_class(_request(Attachment("s", "", uri=_b64(PNG)))) == "image"
    assert media_class(_request(Attachment("d", "", uri="data:application/pdf,x"))) == "pdf"
    assert media_class(_request(Attachment("t", "", uri="data:,hello"))) == "text"
    assert media_class(_request(Attachment("u", "", uri="https://x/y"))) == "text"
    assert media_class(_request(Attachment("bad", "", uri="data:no-comma"))) == "text"


# --------------------------------------------------------------- media_classes


def test_media_classes_is_empty_without_attachments() -> None:
    assert media_classes(_request()) == frozenset()


def test_media_classes_keeps_every_class_a_mixed_ask_carries() -> None:
    """The set, not the hardest class: a picture beside a PDF needs both (R13)."""
    pdf = Attachment("d.pdf", "application/pdf", data=b"%PDF-1.4")
    text = Attachment("a.txt", "text/plain", data=b"x")
    image = Attachment("s.jpg", "image/jpeg", data=b"j")
    assert media_classes(_request(text, pdf, image)) == frozenset({"text", "pdf", "image"})
    assert media_class(_request(text, pdf, image)) == "image"  # the older, collapsing answer


# ---------------------------------------------------------------- resolve_attachments


def test_base64_data_uri_becomes_inline_bytes_and_keeps_the_attachments_type() -> None:
    request = _request(Attachment("scan.png", "image/png", uri=_b64(PNG, "image/x-other")))
    (resolved,) = resolve_attachments(request).attachments
    assert resolved == Attachment("scan.png", "image/png", data=PNG)
    assert resolved.uri is None


def test_percent_encoded_data_uri_and_the_type_comes_from_the_uri_when_absent() -> None:
    request = _request(Attachment("n", "", uri="data:text/plain;charset=utf-8,hi%20there%21"))
    (resolved,) = resolve_attachments(request).attachments
    assert (resolved.mime_type, resolved.data) == ("text/plain", b"hi there!")


def test_data_uri_without_a_type_defaults_to_text_plain() -> None:
    (resolved,) = resolve_attachments(_request(Attachment("n", "", uri="data:,x"))).attachments
    assert (resolved.mime_type, resolved.data) == ("text/plain", b"x")
    base64_only = "data:;base64," + base64.b64encode(b"yz").decode("ascii")
    (other,) = resolve_attachments(_request(Attachment("m", "", uri=base64_only))).attachments
    assert (other.mime_type, other.data) == ("text/plain", b"yz")


def test_other_schemes_and_inline_data_stay_as_they_are() -> None:
    plain = _request(
        Attachment("d.pdf", "application/pdf", uri="file:///tmp/d.pdf"),
        Attachment("a.txt", "text/plain", data=b"x"),
        Attachment("h", "text/html", uri="https://example.test/page"),
    )
    assert resolve_attachments(plain) is plain
    mixed = _request(
        Attachment("d.pdf", "application/pdf", uri="file:///tmp/d.pdf"),
        Attachment("s.png", "image/png", uri=_b64(PNG)),
    )
    resolved = resolve_attachments(mixed)
    assert resolved.attachments[0] is mixed.attachments[0]
    assert resolved.attachments[1].data == PNG
    assert (resolved.task, resolved.instructions, resolved.question, resolved.shape) == (
        mixed.task,
        mixed.instructions,
        mixed.question,
        mixed.shape,
    )


def test_scheme_is_matched_case_insensitively_and_base64_whitespace_is_tolerated() -> None:
    encoded = base64.b64encode(PNG).decode("ascii")
    spaced = f"DATA:image/png;base64,{encoded[:4]}\n{encoded[4:]}"
    (resolved,) = resolve_attachments(_request(Attachment("s", "", uri=spaced))).attachments
    assert (resolved.mime_type, resolved.data) == ("image/png", PNG)


@pytest.mark.parametrize(
    "uri",
    ["data:image/png;base64", f"data:image/png;base64,{SECRET}"],
    ids=["no-comma", "not-base64"],
)
def test_malformed_data_uri_is_permanent_and_names_the_attachment_not_the_content(
    uri: str,
) -> None:
    request = _request(Attachment("the-scan", "image/png", uri=uri))
    with pytest.raises(PermanentInferenceError) as info:
        resolve_attachments(request)
    message = str(info.value)
    assert "the-scan" in message
    assert SECRET not in message
    assert "base64," not in message


def test_a_missing_stored_file_is_a_zero_call_preflight_failure() -> None:
    """#1085: nothing was sent, so the error must not claim an engine call."""
    request = _request(Attachment("gone.png", "image/png", uri="files://sha256/" + "0" * 64))
    with pytest.raises(AttachmentError, match=r"gone\.png") as info:
        resolve_attachments(request, lambda uri: None)
    assert info.value.calls == 0


def test_an_oversized_stored_file_is_a_zero_call_preflight_failure() -> None:
    """#1085: the inline cap rejects before egress, like the ``data:`` paths."""
    request = _request(
        Attachment("huge.bin", "application/octet-stream", uri="files://sha256/" + "0" * 64)
    )
    too_big = b"x" * (MAX_INLINE_BYTES + 1)
    with pytest.raises(AttachmentError, match="more than") as info:
        resolve_attachments(request, lambda uri: ("application/octet-stream", too_big))
    assert info.value.calls == 0
