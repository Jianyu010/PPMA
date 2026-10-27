"""Offline Feishu/Lark open-platform server: tenant tokens, chats, message history and sends.

It speaks the subset of ``open.feishu.cn`` (and ``open.larksuite.com``) a connector needs, with
no network: tenant access token minting, the chat list, a chat's message history with time cursor
and page tokens, and bot sends. Like the provider, a send carries a ``uuid`` idempotency key: the
same uuid within the provider's window returns the original message and creates no second one.

The fake can hold a response back after recording it (``lose_response``), answer 429 with
``Retry-After``, or answer 500 — the three ways a send becomes ambiguous — so a connector's
recovery path is exercised without a real tenant.
"""

import copy
import json
import re
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx

APP_ID = "cli_offline_feishu"
APP_SECRET = "offline-feishu-app-secret"
TOKEN = "t-offline-feishu"
CONTROL = "offline-feishu-control-key"
"""The key the ``/_test/`` routes require; never a provider credential."""
NOW = datetime(2026, 10, 20, 9, tzinfo=UTC)
"""The fake's own "now", so message times never depend on when a test runs."""
TENANT = "tk_offline_tenant"
BOT = {"id": "ou_offline_bot", "sender_type": "app", "tenant_key": TENANT}
"""The connector's own identity: what the token belongs to, and how an echo looks."""

INVALID_TOKEN = 99991663
"""Feishu's code for an expired or mismatched tenant access token."""
INVALID_CREDENTIALS = 10003
"""Feishu's code for an app id or secret the platform does not know."""
RATE_LIMITED = 99991400
"""Feishu's code for a per-app frequency limit."""
CHAT_NOT_FOUND = 230002
BOT_NOT_IN_CHAT = 230013
"""Chat-level refusals: the chat does not exist, or the app is not a member of it."""


class FakeFeishu:
    """Usable through MockTransport or actual loopback HTTP, with no Feishu calls."""

    def __init__(self, *, page_size: int = 2) -> None:
        self.chats: dict[str, dict[str, Any]] = {}
        self.history: dict[str, list[dict[str, Any]]] = {}
        self.sequence = 0
        self.page_size = page_size
        self.requests: list[tuple[str, str]] = []
        self.sent: list[tuple[str, str, str, str]] = []
        """``(chat_id, text, uuid, message_id)`` for each message this fake accepted."""
        self.unavailable: int | None = None
        self.business_error: int | None = None
        """A Feishu ``code`` every data route answers with, in a 200 body, as the provider does."""
        self.rate_limited = 0
        """How many more token or data requests answer 429."""
        self.retry_after = 1
        self.lose_response = 0
        """How many more sends are recorded upstream and then answered with a 500."""
        self.server: ThreadingHTTPServer | None = None
        self.worker: threading.Thread | None = None
        self.lock = threading.RLock()
        self.now = NOW

    # ---------------------------------------------------------------- fixtures

    def add_chat(self, chat_id: str, name: str, *, tenant: str = TENANT) -> None:
        """A chat the app is a member of; ``tenant_key`` is the workspace it belongs to."""
        with self.lock:
            self.chats[chat_id] = {"chat_id": chat_id, "name": name, "tenant_key": tenant}
            self.history.setdefault(chat_id, [])

    def receive(
        self,
        chat_id: str,
        text: str,
        *,
        sender: str = "ou_offline_user",
        sender_type: str = "user",
        message_id: str | None = None,
        create_time: datetime | None = None,
    ) -> str:
        """Record one message in a chat, as someone writing there does; returns its id."""
        with self.lock:
            if chat_id not in self.chats:
                raise KeyError(f"unknown chat {chat_id}")
            self.sequence += 1
            identifier = message_id or f"om_{self.sequence:08d}"
            stamp = (create_time or self.now).astimezone(UTC)
            self.history[chat_id].append(
                {
                    "message_id": identifier,
                    "chat_id": chat_id,
                    "msg_type": "text",
                    "create_time": str(int(stamp.timestamp() * 1000)),
                    "sender": {
                        "id": sender,
                        "id_type": "open_id",
                        "sender_type": sender_type,
                        "tenant_key": self.chats[chat_id]["tenant_key"],
                    },
                    "body": {"content": json.dumps({"text": text})},
                }
            )
            return identifier

    def sent_texts(self, chat_id: str | None = None) -> list[str]:
        """The text of every message this fake accepted, in order."""
        with self.lock:
            return [text for chat, text, _, _ in self.sent if chat_id is None or chat == chat_id]

    # ---------------------------------------------------------------- routes

    def respond(self, request: httpx.Request) -> httpx.Response:
        with self.lock:
            if request.url.path.startswith("/_test/"):
                if request.headers.get("X-Test-Control-Key") != CONTROL:
                    return httpx.Response(403)
                if request.url.path == "/_test/state" and request.method == "GET":
                    return httpx.Response(200, json={"requests": self.requests, "sent": self.sent})
                return httpx.Response(404)
            self.requests.append((request.method, request.url.path))
            if self.rate_limited > 0:
                self.rate_limited -= 1
                return httpx.Response(
                    429, headers={"Retry-After": str(self.retry_after)}, json={"code": RATE_LIMITED}
                )
            if self.unavailable:
                return httpx.Response(self.unavailable)
            path = request.url.path.removeprefix("/open-apis")
            if path == "/auth/v3/tenant_access_token/internal" and request.method == "POST":
                return self._token(request)
            if self.business_error is not None:
                return _body({"code": self.business_error, "msg": "refused offline"})
            if not _bearer(request.headers.get("Authorization")):
                return _body({"code": INVALID_TOKEN, "msg": "invalid access token"})
            if path == "/im/v1/chats" and request.method == "GET":
                return self._chats(request)
            if path == "/im/v1/messages" and request.method == "GET":
                return self._messages(request)
            if path == "/im/v1/messages" and request.method == "POST":
                return self._send(request)
            return httpx.Response(404, json={"code": 404, "msg": "no such route"})

    def _token(self, request: httpx.Request) -> httpx.Response:
        try:
            body = json.loads(request.content)
        except ValueError:
            return _body({"code": INVALID_CREDENTIALS, "msg": "invalid request"})
        if body.get("app_id") != APP_ID or body.get("app_secret") != APP_SECRET:
            return _body({"code": INVALID_CREDENTIALS, "msg": "app not found"})
        return _body(
            {
                "code": 0,
                "msg": "ok",
                "tenant_access_token": TOKEN,
                "expire": 7200,
            }
        )

    def _chats(self, request: httpx.Request) -> httpx.Response:
        records = [copy.deepcopy(chat) for chat in self.chats.values()]
        return _page(records, request.url.params, "items", self.page_size)

    def _messages(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        if params.get("container_id_type") != "chat":
            return _body({"code": 400, "msg": "only chat containers are served"})
        chat_id = params.get("container_id", "")
        if chat_id not in self.chats:
            return _body({"code": CHAT_NOT_FOUND, "msg": "chat not found"})
        # Feishu's window is in seconds, its message stamps are in milliseconds (#1524).
        start = int(params.get("start_time") or "0") * 1000
        end = int(params.get("end_time") or self.now.timestamp() * 1000)
        wanted = [
            copy.deepcopy(message)
            for message in self.history[chat_id]
            if start <= int(message["create_time"]) <= end
        ]
        return _page(wanted, params, "items", self.page_size)

    def _send(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        if params.get("receive_id_type") != "chat_id":
            return _body({"code": 400, "msg": "receive_id_type must be chat_id"})
        try:
            body = json.loads(request.content)
            chat_id = body["receive_id"]
            text = json.loads(body["content"])["text"]
        except (ValueError, KeyError, TypeError):
            return _body({"code": 400, "msg": "invalid message content"})
        if body.get("msg_type") != "text":
            return _body({"code": 400, "msg": "only text is served"})
        if chat_id not in self.chats:
            return _body({"code": CHAT_NOT_FOUND, "msg": "chat not found"})
        if self.chats[chat_id].get("app_present") is False:
            return _body({"code": BOT_NOT_IN_CHAT, "msg": "bot is not in the chat"})
        uuid = body.get("uuid")
        if uuid:
            for _, _, sent_uuid, sent_id in self.sent:
                if sent_uuid == uuid:
                    # The same uuid names the same message: no second one appears.
                    return _body({"code": 0, "msg": "ok", "data": {"message_id": sent_id}})
        if self.lose_response > 0:
            self.lose_response -= 1
            recorded = self._record(chat_id, str(text), uuid)
            return _body({"code": 500, "msg": "upstream error"})
        recorded = self._record(chat_id, str(text), uuid)
        return _body({"code": 0, "msg": "ok", "data": {"message_id": recorded}})

    def _record(self, chat_id: str, text: str, uuid: Any) -> str:
        """Record a bot message in the history, as the provider does before it answers."""
        self.sequence += 1
        identifier = f"om_bot_{self.sequence:08d}"
        stamp = self.now
        self.history[chat_id].append(
            {
                "message_id": identifier,
                "chat_id": chat_id,
                "msg_type": "text",
                "create_time": str(int(stamp.timestamp() * 1000)),
                "sender": dict(BOT),
                "body": {"content": json.dumps({"text": text})},
            }
        )
        self.sent.append((chat_id, text, str(uuid or ""), identifier))
        return identifier

    # ---------------------------------------------------------------- loopback

    def start(self) -> str:
        """Random loopback socket; serves the same routes as ``respond``."""
        upstream = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                self._respond("GET")

            def do_POST(self) -> None:
                self._respond("POST")

            def _respond(self, method: str) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                answer = upstream.respond(
                    httpx.Request(
                        method,
                        "http://127.0.0.1" + self.path,
                        headers=dict(self.headers),
                        content=body,
                    )
                )
                self.send_response(answer.status_code)
                for name, value in answer.headers.items():
                    if name.lower() not in {"content-length", "transfer-encoding", "connection"}:
                        self.send_header(name, value)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer.content)))
                self.end_headers()
                self.wfile.write(answer.content)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        return f"http://127.0.0.1:{self.server.server_port}/open-apis"

    def close(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self.worker:
            self.worker.join(timeout=5)


def _bearer(header: str | None) -> bool:
    return header == f"Bearer {TOKEN}"


def _body(payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json=payload)


def _page(
    records: list[dict[str, Any]], params: httpx.QueryParams, key: str, page_size: int
) -> httpx.Response:
    """A page-token walk, as Feishu's list routes do it: an opaque token, ``has_more``."""
    token = params.get("page_token", "")
    offset = int(token) if re.fullmatch(r"[0-9]+", token or "") else 0
    following = offset + page_size
    data: dict[str, Any] = {key: records[offset:following], "has_more": following < len(records)}
    if data["has_more"]:
        data["page_token"] = str(following)
    return _body({"code": 0, "msg": "ok", "data": data})
