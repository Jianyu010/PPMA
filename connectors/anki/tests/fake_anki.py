"""An in-memory AnkiConnect stand-in, offline and free (#1002).

The same fake is served two ways: as an ``httpx.MockTransport`` for client and connector tests, and
as a real loopback ``ThreadingHTTPServer`` for the CLI's ``--check``, so a test can prove the
connector speaks the add-on's wire format without Anki, a network or a model.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx

API_VERSION = 6
MODEL = "Basic"


def _deck_of(query: str) -> str:
    """Read the deck a search query names; the fake only needs the quoted deck form."""
    marker = 'deck:"'
    start = query.find(marker)
    if start < 0:
        return ""
    rest = query[start + len(marker) :]
    end = rest.find('"')
    return rest if end < 0 else rest[:end]


class FakeAnki:
    """A minimal collection: decks, revlog rows, notes, cards and their due counts."""

    def __init__(
        self,
        *,
        decks: Sequence[str] = ("Default",),
        version: int = API_VERSION,
        model: str = MODEL,
    ) -> None:
        self.version_reported = version
        self.model = model
        self.decks: dict[str, list[list[int]]] = {name: [] for name in decks}
        self.due: dict[str, dict[str, int]] = {name: {"due": 0, "new": 0} for name in decks}
        self.notes: dict[int, dict[str, Any]] = {}
        self.cards: dict[int, dict[str, Any]] = {}
        self.down = False
        self.add_error: str | None = None
        self.mangle: str | None = None
        self.refusals: dict[str, str] = {}
        self.add_calls: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self._ids = 1000

    # ---------------------------------------------------------------- fixtures
    def add_deck(self, name: str) -> None:
        """Add a deck after construction."""
        self.decks.setdefault(name, [])
        self.due.setdefault(name, {"due": 0, "new": 0})

    def note(
        self,
        deck: str,
        *,
        fields: dict[str, str] | None = None,
        tags: Sequence[str] = (),
        model: str | None = None,
    ) -> tuple[int, int]:
        """Create one note and its only card directly, as if Anki already had them."""
        note_id = self._next()
        card_id = self._next()
        values = fields or {"Front": f"card {note_id}"}
        self.cards[card_id] = {"cardId": card_id, "note": note_id, "deckName": deck}
        self.notes[note_id] = {
            "noteId": note_id,
            "modelName": model or self.model,
            "tags": list(tags),
            "fields": {
                name: {"value": value, "order": index}
                for index, (name, value) in enumerate(values.items())
            },
            "cards": [card_id],
        }
        return note_id, card_id

    def review(
        self,
        deck: str,
        card_id: int,
        *,
        review_id: int,
        ease: int = 3,
        review_type: int = 1,
        interval: int = 10,
        previous: int = 5,
    ) -> None:
        """Append one revlog row in Anki's nine-column shape."""
        self.decks[deck].append(
            [review_id, card_id, 0, ease, interval, previous, 2500, 4000, review_type]
        )

    # ---------------------------------------------------------------- AnkiConnect
    def _next(self) -> int:
        self._ids += 1
        return self._ids

    def _duplicate(self, deck: str, fields: dict[str, str]) -> bool:
        """Whether a note in this deck already holds the same values in these fields."""
        for note in self.notes.values():
            card = self.cards.get(note["cards"][0]) if note["cards"] else None
            if card is None or card["deckName"] != deck:
                continue
            stored = {name: cell["value"] for name, cell in note["fields"].items()}
            if all(stored.get(name) == value for name, value in fields.items()):
                return True
        return False

    def handle(self, action: str, params: dict[str, Any]) -> tuple[Any, str | None]:
        """Answer one action the way AnkiConnect does: a result or an error string."""
        self.calls.append(action)
        if action == "version":
            return self.version_reported, None
        if action == "deckNames":
            return sorted(self.decks), None
        if action == "cardReviews":
            deck = str(params.get("deck"))
            if deck not in self.decks:
                return None, f"deck was not found: {deck}"
            start = int(params.get("startID") or 0)
            return [list(row) for row in self.decks[deck] if row[0] >= start], None
        if action == "cardsInfo":
            cards = []
            for card_id in params.get("cards") or []:
                card = self.cards.get(int(card_id))
                if card is None:
                    return None, f"card was not found: {card_id}"
                cards.append(dict(card))
            return cards, None
        if action == "notesInfo":
            notes = []
            for note_id in params.get("notes") or []:
                note = self.notes.get(int(note_id))
                if note is None:
                    return None, f"note was not found: {note_id}"
                notes.append(json.loads(json.dumps(note)))
            return notes, None
        if action == "findNotes":
            tag = str(params.get("query") or "").removeprefix("tag:")
            return [
                note_id
                for note_id, note in self.notes.items()
                if any(str(item).startswith(tag) for item in note["tags"])
            ], None
        if action == "findCards":
            deck = _deck_of(str(params.get("query") or ""))
            if deck not in self.decks:
                return [], None
            key = "new" if "is:new" in str(params.get("query")) else "due"
            return list(range(1, self.due[deck][key] + 1)), None
        if action == "addNote":
            return self._add_note(dict(params.get("note") or {}))
        return None, f"unsupported action: {action}"

    def _add_note(self, note: dict[str, Any]) -> tuple[Any, str | None]:
        """Create a note unless the fake was told to refuse, refuse duplicates or mangle it."""
        self.add_calls.append(note)
        if self.add_error is not None:
            return None, self.add_error
        deck = str(note.get("deckName"))
        if deck not in self.decks:
            return None, f"deck was not found: {deck}"
        if str(note.get("modelName")) != self.model:
            return None, f"model was not found: {note.get('modelName')}"
        fields = {str(name): str(value) for name, value in dict(note.get("fields") or {}).items()}
        options = dict(note.get("options") or {})
        if not options.get("allowDuplicate", True) and self._duplicate(deck, fields):
            return None, "cannot create note because it is a duplicate"
        tags = [str(tag) for tag in note.get("tags") or []]
        note_id, _ = self.note(deck, fields=fields, tags=tags)
        if self.mangle is not None:
            first = next(iter(self.notes[note_id]["fields"]))
            self.notes[note_id]["fields"][first]["value"] = self.mangle
        return note_id, None

    def answer(self, action: str, params: dict[str, Any]) -> tuple[Any, str | None]:
        """Refuse the configured action, as an add-on with a missing or rejected feature would."""
        if action in self.refusals:
            return None, self.refusals[action]
        return self.handle(action, params)

    def transport(self) -> httpx.MockTransport:
        """Serve the fake over ``httpx`` without opening a socket."""

        def handler(request: httpx.Request) -> httpx.Response:
            if self.down:
                raise httpx.ConnectError("connection refused", request=request)
            body = json.loads(request.content or b"{}")
            result, error = self.answer(str(body.get("action")), dict(body.get("params") or {}))
            return httpx.Response(200, json={"result": result, "error": error})

        return httpx.MockTransport(handler)


@contextmanager
def serving(fake: FakeAnki) -> Iterator[str]:
    """Serve the fake on an ephemeral loopback port and yield its URL."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if fake.down:
                self.send_response(503)
                self.end_headers()
                return
            result, error = fake.answer(str(body.get("action")), dict(body.get("params") or {}))
            payload = json.dumps({"result": result, "error": error}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: Any) -> None:
            """Stay quiet: the test output is the assertion, not the server's log."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
