"""Feishu/Lark open-platform client: tenant token, chat list, message history and text sends.

Only the routes this connector uses are implemented, each with a bounded answer. Feishu answers
business errors with HTTP 200 and a non-zero ``code``, so the code decides, not the status alone.
The taxonomy is deliberately narrow (#1524):

- :class:`AuthError` — the app's credential or its permission in the tenant was refused; PPMA
  reports the connector disconnected and does not retry a send with the same credential.
- :class:`RateLimited` — ``429`` (or Feishu's frequency code), with the provider's ``Retry-After``.
- :class:`RefusedError` — a permanent, chat-level refusal (unknown chat, app not a member): no
  message was created, so the command is ``rejected`` rather than reconciled.
- :class:`ProviderError` — anything else (5xx, timeout, an unknown business code): for a send this
  is **ambiguous**, and only reconciliation against history may decide what happened.

Nothing outside this module sees a response body, a token or a message's text in an error: reasons
are built from fixed text and the numeric code.
"""

import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from ppma_feishu.credentials import Credentials

BASE_FEISHU = "https://open.feishu.cn/open-apis"
BASE_LARK = "https://open.larksuite.com/open-apis"
"""The two regions' open-platform roots; the connector's ``--base`` picks one explicitly."""

TOKEN_PATH = "/auth/v3/tenant_access_token/internal"
CHATS_PATH = "/im/v1/chats"
MESSAGES_PATH = "/im/v1/messages"

PAGE_SIZE = 50
"""Messages per history page; Feishu's maximum for this route."""

MAX_PAGES = 20
"""Pages one ``chats()`` walk or one ``messages()`` continuation may read: a bounded answer even
when the provider keeps saying there is more."""

MAX_RETRY_AFTER = 60.0

TOKEN_CODES = frozenset({99991661, 99991663, 99991668})
"""Feishu codes for a missing, expired or mismatched tenant access token."""
CREDENTIAL_CODES = frozenset({10003, 10014, 10015})
"""An app id or secret the platform does not accept."""
RATE_CODES = frozenset({99991400, 99991401, 230020})
"""The app's frequency limit, on the token or the message route."""
CHAT_CODES = frozenset({230002, 230013, 230027})
"""Chat not found, app not in the chat, no permission to send there: nothing was applied."""


class FeishuError(Exception):
    """A bounded public diagnostic; never a raw response body, token or message text."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


class ProviderError(FeishuError):
    """Transient or unknown: for a send, whether it left is unknown until reconciliation."""


class AuthError(FeishuError):
    """The credential or the granted permission was refused; no retry with the same credential."""


class RateLimited(FeishuError):
    """The provider's frequency limit; ``retry_after`` is what it asked the caller to wait."""

    def __init__(self, status: int, reason: str, retry_after: float) -> None:
        super().__init__(status, reason)
        self.retry_after = retry_after


class RefusedError(FeishuError):
    """A permanent chat-level refusal: the provider created no message."""


@dataclass(frozen=True)
class Page:
    """One history page: its messages, whether more exist, and the token that continues it."""

    items: tuple[dict[str, Any], ...]
    has_more: bool
    page_token: str | None


def _retry_after(response: httpx.Response) -> float:
    try:
        value = float(response.headers.get("Retry-After", "1"))
    except ValueError:
        return 1.0
    return min(max(value, 0.0), MAX_RETRY_AFTER)


class TenantTokens:
    """Mint and cache the tenant access token; only this class holds the secret's use."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        credentials: Credentials,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client = client
        self._credentials = credentials
        self._clock = clock
        self._token: str | None = None
        self._expires_at = 0.0

    async def token(self, *, force: bool = False) -> str:
        """The cached token, minted again when absent, expired, or ``force``d after a refusal."""
        now = self._clock()
        if self._token is not None and not force and now < self._expires_at - 120:
            return self._token
        try:
            response = await self._client.post(
                TOKEN_PATH,
                json={
                    "app_id": self._credentials.app_id,
                    "app_secret": self._credentials.app_secret,
                },
            )
        except httpx.TimeoutException:
            raise ProviderError(504, "Feishu did not answer the token request in time.") from None
        except httpx.TransportError:
            raise ProviderError(503, "Feishu is unreachable for the token request.") from None
        if response.status_code == 429:
            raise RateLimited(429, "Feishu is rate-limiting this app.", _retry_after(response))
        if response.status_code >= 500:
            raise ProviderError(
                response.status_code, f"Feishu is unavailable (HTTP {response.status_code})."
            )
        body = _json(response)
        code = body.get("code")
        if response.status_code in {401, 403} or code in CREDENTIAL_CODES:
            raise AuthError(401, "Feishu refused the app id or secret.")
        if code in RATE_CODES:
            raise RateLimited(429, "Feishu is rate-limiting this app.", _retry_after(response))
        token = body.get("tenant_access_token")
        if code != 0 or not isinstance(token, str) or not token:
            raise ProviderError(502, f"Feishu refused the token request (code {code}).")
        try:
            expire = float(body.get("expire") or 0)
        except (TypeError, ValueError):
            expire = 0.0
        self._token = token
        self._expires_at = now + expire
        return token

    def invalidate(self) -> None:
        """Forget the cached token; the next call mints a new one."""
        self._token = None
        self._expires_at = 0.0


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        raise ProviderError(502, "Feishu's answer was not JSON.") from None
    return body if isinstance(body, dict) else {}


class FeishuAPI:
    """The provider routes this connector uses; every failure is one of the four above."""

    def __init__(
        self,
        credentials: Credentials,
        *,
        base: str = BASE_FEISHU,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 20.0,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base.rstrip("/"), transport=transport, timeout=timeout
        )
        self._tokens = TenantTokens(self._client, credentials)
        self._credentials = credentials
        self._region = "larksuite.com" if base.rstrip("/") == BASE_LARK else "feishu.cn"

    async def aclose(self) -> None:
        """Release the HTTP client."""
        await self._client.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        payload: Mapping[str, Any] | None = None,
        retry_token: bool = True,
    ) -> dict[str, Any]:
        token = await self._tokens.token()
        try:
            response = await self._client.request(
                method,
                path,
                params=params,
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.TimeoutException:
            raise ProviderError(504, "Feishu did not answer in time.") from None
        except httpx.TransportError:
            raise ProviderError(503, "Feishu is unreachable.") from None
        if response.status_code == 429:
            raise RateLimited(429, "Feishu is rate-limiting this app.", _retry_after(response))
        if response.status_code >= 500:
            raise ProviderError(
                response.status_code, f"Feishu is unavailable (HTTP {response.status_code})."
            )
        body = _json(response)
        code = body.get("code")
        if response.status_code in {401, 403} or code in TOKEN_CODES:
            if retry_token:
                await self._tokens.token(force=True)
                return await self._request(
                    method, path, params=params, payload=payload, retry_token=False
                )
            raise AuthError(401, "Feishu refused this app's access token.")
        if code in CREDENTIAL_CODES:
            raise AuthError(401, "Feishu refused the app id or secret.")
        if code in RATE_CODES:
            raise RateLimited(429, "Feishu is rate-limiting this app.", _retry_after(response))
        if code in CHAT_CODES:
            raise RefusedError(403, "Feishu refused this chat for the app.")
        if code != 0:
            raise ProviderError(502, f"Feishu refused the request (code {code}).")
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    async def _document_response(
        self, document_id: str, token: str
    ) -> tuple[httpx.Response, dict[str, Any]]:
        """One bounded read of the raw-content route; the caller applies the taxonomy.

        The body is read before the connection closes, so the caller can decide from the status,
        the business code and ``Retry-After`` together — the same three inputs ``_request`` uses.
        """
        chunks = bytearray()
        try:
            async with self._client.stream(
                "GET",
                f"/docx/v1/documents/{document_id}/raw_content",
                headers={"Authorization": f"Bearer {token}"},
            ) as response:
                async for chunk in response.aiter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > 1_000_000:
                        raise ProviderError(
                            502, "Feishu document response exceeded the size limit."
                        )
        except httpx.TimeoutException:
            raise ProviderError(504, "Feishu did not answer in time.") from None
        except httpx.TransportError:
            raise ProviderError(503, "Feishu is unreachable.") from None
        try:
            parsed = json.loads(chunks)
        except (ValueError, UnicodeDecodeError):
            parsed = None
        return response, parsed if isinstance(parsed, dict) else {}

    async def read_document(self, url: str) -> dict[str, object]:
        """Read an explicitly named upgraded document, bounded before parsing its response."""
        try:
            parsed_url = urlsplit(url)
            host = parsed_url.hostname or ""
            port = parsed_url.port
        except ValueError:
            raise RefusedError(400, "Invalid document URL.") from None
        match = re.fullmatch(r"/docx/([A-Za-z0-9]{1,128})/?", parsed_url.path)
        if (
            parsed_url.scheme != "https"
            or not host.endswith("." + self._region)
            or parsed_url.username
            or parsed_url.password
            or port not in (None, 443)
            or not match
        ):
            raise RefusedError(400, "Expected a document URL in the configured Feishu/Lark region.")
        document_id = match.group(1)
        token = await self._tokens.token()
        response, body = await self._document_response(document_id, token)
        code = body.get("code")
        if response.status_code in {401, 403} or code in TOKEN_CODES:
            # The same one forced refresh every other route gets before an AuthError.
            token = await self._tokens.token(force=True)
            response, body = await self._document_response(document_id, token)
            code = body.get("code")
            if response.status_code in {401, 403} or code in TOKEN_CODES:
                raise AuthError(401, "Feishu refused this app's access token.")
        if response.status_code == 429:
            raise RateLimited(429, "Feishu is rate-limiting this app.", _retry_after(response))
        if response.status_code >= 500:
            raise ProviderError(
                response.status_code, f"Feishu is unavailable (HTTP {response.status_code})."
            )
        if code in CREDENTIAL_CODES:
            raise AuthError(401, "Feishu refused the app id or secret.")
        if code in RATE_CODES:
            raise RateLimited(429, "Feishu is rate-limiting this app.", _retry_after(response))
        if code != 0:
            raise ProviderError(
                502, "Feishu refused the document; check its application access and permissions."
            )
        if response.status_code >= 400:
            raise ProviderError(response.status_code, "Feishu could not read this document.")
        data = body.get("data")
        text = data.get("content") if isinstance(data, dict) else None
        if not isinstance(text, str):
            raise ProviderError(502, "Feishu did not return document text.")
        return {
            "document_id": document_id,
            "source_url": f"https://{host}/docx/{document_id}",
            "text": text[:20000],
            "truncated": len(text) > 20000,
        }

    async def chats(self) -> list[dict[str, Any]]:
        """Every chat the app is a member of, through at most ``MAX_PAGES`` pages."""
        found: list[dict[str, Any]] = []
        token: str | None = None
        for _ in range(MAX_PAGES):
            params: dict[str, Any] = {"page_size": 100}
            if token:
                params["page_token"] = token
            data = await self._request("GET", CHATS_PATH, params=params)
            found.extend(item for item in data.get("items") or [] if isinstance(item, dict))
            token = data.get("page_token") if data.get("has_more") else None
            if not token:
                break
        return found

    async def messages(self, chat_id: str, *, after_ms: int, page_token: str | None = None) -> Page:
        """One page of a chat's history, oldest first, from ``after_ms`` (milliseconds)."""
        params: dict[str, Any] = {
            "container_id_type": "chat",
            "container_id": chat_id,
            "start_time": str(max(after_ms, 0) // 1000),
            "page_size": PAGE_SIZE,
            "sort_type": "ByCreateTimeAsc",
        }
        if page_token:
            params["page_token"] = page_token
        data = await self._request("GET", MESSAGES_PATH, params=params)
        items = tuple(item for item in data.get("items") or [] if isinstance(item, dict))
        following = data.get("page_token") if data.get("has_more") else None
        return Page(
            items=items,
            has_more=bool(following),
            page_token=str(following) if following else None,
        )

    async def send_text(self, chat_id: str, text: str, *, uuid: str) -> str:
        """Send one text message; ``uuid`` makes a retry the same message, never a second one."""
        data = await self._request(
            "POST",
            MESSAGES_PATH,
            params={"receive_id_type": "chat_id"},
            payload={
                "receive_id": chat_id,
                "msg_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
                "uuid": uuid,
            },
        )
        message_id = data.get("message_id")
        if not isinstance(message_id, str) or not message_id:
            # The provider accepted the request but did not name the message: for the caller this
            # is as ambiguous as a timeout, and reconciliation decides it.
            raise ProviderError(502, "Feishu did not name the sent message.")
        return message_id

    async def ping(self) -> str:
        """Mint (or reuse) a token and return nothing sensitive: what ``--check`` needs."""
        await self._tokens.token()
        return self._credentials.app_id
