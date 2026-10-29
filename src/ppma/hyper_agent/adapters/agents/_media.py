"""Media handling shared by the ``ask`` adapters (plan §3 "M1b"; spec §13.3).

An event may carry images or PDFs with no text. Which agent can read them is configuration, not a
Core rule: ``media_class`` names the request's media (``image``, ``pdf``, ``text`` or ``None`` when
there is nothing attached) so ``RoutingAgent`` can try ``"<task>@<media>"`` first, and
``media_classes`` names *every* class the attachments belong to, which is what the local router
needs to decide whether one model can take the whole request (a picture beside a PDF needs both).
``resolve_attachments`` is what the real adapters call before rendering: an attachment whose
``uri`` is a ``data:`` URI becomes inline bytes (its media type taken from the URI when the
attachment names none), and one whose ``uri`` is ``files://sha256/<hex>`` (a file the PPMA app
imported, #354) is read through the ``files`` resolver ``bootstrap`` hands the agent (the data
directory's file store) and inlined too, up to ``MAX_INLINE_BYTES``. Any other scheme stays a
reference for the agent to fetch. A malformed ``data:`` URI, a stored file that is gone or one too
big to inline is an ``AttachmentError`` (permanent) that names the attachment, never its content.
Stdlib only (invariant 5).
"""

from __future__ import annotations

import base64
import binascii
import urllib.parse
from collections.abc import Callable
from dataclasses import replace

from ppma.hyper_agent.ports import AskRequest, Attachment, AttachmentError

IMAGE = "image"
PDF = "pdf"
TEXT = "text"

FileResolver = Callable[[str], "tuple[str, bytes] | None"]
"""Reads a ``files://`` URI: ``(media type, bytes)``, or ``None`` when it names no stored file."""

MAX_INLINE_BYTES = 20 * 1024 * 1024
"""The largest stored file inlined into a question (the import route refuses bigger ones)."""

_FILES_SCHEME = "files://"
_DATA_SCHEME = "data:"
_BASE64 = "base64"
_BASE64_WS_DELETE = str.maketrans(
    "",
    "",
    # Preserve split()'s Unicode whitespace handling without millions of tokens.
    "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000",
)
_DEFAULT_DATA_MEDIA_TYPE = "text/plain"  # RFC 2397: the media type when the URI omits it


def _is_data_uri(uri: str | None) -> bool:
    return uri is not None and uri[: len(_DATA_SCHEME)].lower() == _DATA_SCHEME


def _split_data_uri(uri: str) -> tuple[str, bool, str]:
    """``(media type or "", base64?, payload)`` of a ``data:`` URI; ``ValueError`` if malformed."""
    header, sep, payload = uri[len(_DATA_SCHEME) :].partition(",")
    if not sep:
        raise ValueError("no comma")
    tokens = [token.strip() for token in header.split(";")] if header else []
    is_base64 = bool(tokens) and tokens[-1].lower() == _BASE64
    if is_base64:
        tokens = tokens[:-1]
    media_type = tokens[0].lower() if tokens and "/" in tokens[0] else ""
    return media_type, is_base64, payload


def _mime(attachment: Attachment) -> str:
    """The attachment's media type (parameters dropped), else its ``data:`` URI's, else ``""``."""
    mime = attachment.mime_type.split(";", 1)[0].strip().lower()
    uri = attachment.uri
    if mime or uri is None or not _is_data_uri(uri):
        return mime
    try:
        media_type, _, _ = _split_data_uri(uri)
    except ValueError:
        return ""
    return media_type


def media_class(request: AskRequest) -> str | None:
    """``image`` if any attachment is ``image/*``, else ``pdf``, else ``text``, else ``None``.

    One class, for choosing a route key: an ask with a picture and a PDF is an image ask. A caller
    asking what the request *needs* rather than what to try first wants :func:`media_classes`.
    """
    if not request.attachments:
        return None
    mimes = [_mime(attachment) for attachment in request.attachments]
    if any(mime.startswith("image/") for mime in mimes):
        return IMAGE
    if any(mime == "application/pdf" for mime in mimes):
        return PDF
    return TEXT


def media_classes(request: AskRequest) -> frozenset[str]:
    """Every class the request's attachments belong to; empty when nothing is attached.

    Unlike :func:`media_class` this does not collapse a mixed ask to its hardest part: a picture
    beside a PDF needs a model that reads both, so a caller deciding whether one model can take the
    whole request must look at the set. An attachment whose type nothing reports counts as text,
    exactly as it does in :func:`media_class`.
    """
    classes: set[str] = set()
    for attachment in request.attachments:
        mime = _mime(attachment)
        if mime.startswith("image/"):
            classes.add(IMAGE)
        elif mime == "application/pdf":
            classes.add(PDF)
        else:
            classes.add(TEXT)
    return frozenset(classes)


def _unsent(message: str) -> AttachmentError:
    """An attachment refusal before any engine call: ``calls = 0``, nothing was sent."""
    error = AttachmentError(message)
    error.calls = 0
    return error


def _decode_data_uri(name: str, uri: str) -> tuple[str, bytes]:
    """Decode a ``data:`` URI; reject oversized data before model egress."""
    try:
        media_type, is_base64, payload = _split_data_uri(uri)
        if is_base64:
            # Bound the raw input *before* split/join allocates another copy.
            # Keep a small allowance for transport whitespace.
            encoded_cap = 4 * ((MAX_INLINE_BYTES + 2) // 3)
            if len(payload) > encoded_cap + max(4, encoded_cap // 20):
                raise _unsent(f"attachment {name!r}: data: URI exceeds inline limit")
            compact = payload.translate(_BASE64_WS_DELETE)
            if len(compact) > encoded_cap:
                raise _unsent(f"attachment {name!r}: data: URI exceeds inline limit")
            data = base64.b64decode(compact, validate=True)
        else:
            # Only a valid %XX triplet saves two bytes after unquoting.
            # Scan UTF-8 sizes in bounded chunks (no full encoded copy).
            too_big = len(payload) > 3 * MAX_INLINE_BYTES
            if not too_big:
                encoded_len = 0
                for start in range(0, len(payload), 64 * 1024):
                    encoded_len += len(payload[start : start + 64 * 1024].encode("utf-8"))
                    if encoded_len > 3 * MAX_INLINE_BYTES:
                        too_big = True
                        break
            if not too_big:
                # This lower bound cheaply rejects obvious oversize input.
                # A valid %XX may save two bytes; malformed '%' saves none.
                too_big = encoded_len - 2 * payload.count("%") > MAX_INLINE_BYTES
            if too_big:
                raise _unsent(f"attachment {name!r}: data: URI exceeds inline limit")
            # Decode bounded slices, avoiding an O(millions) regex/Match pass
            # and never materializing an oversized decoded byte string.
            chunks: list[bytes] = []
            decoded_len = 0
            start = 0
            while start < len(payload):
                end = min(start + 64 * 1024, len(payload))
                if end < len(payload):
                    # Keep a percent escape whole across chunk boundaries.
                    if payload[end - 1] == "%":
                        end -= 1
                    elif payload[end - 2] == "%":
                        end -= 2
                chunk = urllib.parse.unquote_to_bytes(payload[start:end])
                decoded_len += len(chunk)
                if decoded_len > MAX_INLINE_BYTES:
                    raise _unsent(f"attachment {name!r}: data: URI exceeds inline limit")
                chunks.append(chunk)
                start = end
            data = b"".join(chunks)
    except (ValueError, binascii.Error) as exc:
        raise _unsent(f"attachment {name!r}: malformed data: URI ({type(exc).__name__})") from None
    if len(data) > MAX_INLINE_BYTES:
        raise _unsent(f"attachment {name!r}: data: URI exceeds inline limit")
    return media_type, data


def _is_stored(uri: str | None) -> bool:
    return uri is not None and uri.startswith(_FILES_SCHEME)


def _read_stored(name: str, uri: str, files: FileResolver | None) -> tuple[str, bytes]:
    """Read a ``files://`` attachment; gone, unreadable or too big is permanent."""
    found = files(uri) if files is not None else None
    if found is None:
        raise _unsent(f"attachment {name!r}: the stored file is not available")
    media_type, data = found
    if len(data) > MAX_INLINE_BYTES:
        raise _unsent(
            f"attachment {name!r}: {len(data)} bytes is more than {MAX_INLINE_BYTES} to inline"
        )
    return media_type, data


def resolve_attachments(request: AskRequest, files: FileResolver | None = None) -> AskRequest:
    """Inline ``data:`` and ``files://`` attachments; leave every other reference as it is."""
    if not any(
        _is_data_uri(attachment.uri) or _is_stored(attachment.uri)
        for attachment in request.attachments
    ):
        return request
    resolved: list[Attachment] = []
    for attachment in request.attachments:
        if _is_stored(attachment.uri):
            assert attachment.uri is not None
            media_type, data = _read_stored(attachment.name, attachment.uri, files)
            mime_type = attachment.mime_type.strip() or media_type
            resolved.append(Attachment(attachment.name, mime_type, data=data))
            continue
        if attachment.uri is None or not _is_data_uri(attachment.uri):
            resolved.append(attachment)
            continue
        media_type, data = _decode_data_uri(attachment.name, attachment.uri)
        mime_type = attachment.mime_type.strip() or media_type or _DEFAULT_DATA_MEDIA_TYPE
        resolved.append(Attachment(attachment.name, mime_type, data=data))
    return replace(request, attachments=tuple(resolved))
