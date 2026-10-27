"""Deterministic copied-content provenance for outgoing commands (#448).

This supplements declared bindings; it is not a semantic noninterference guarantee. Match
complete claims, structured text values, quoted spans and measurements, after Unicode/case/
whitespace normalization. Paraphrases, inferred facts and bare numbers remain outside its scope.
No matched value is returned or written into audit notes.
"""

import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ppma.core.surface.entry import Entry

# Domain-free: numbers (including ratios/ranges) followed by a unit, or currency amounts.
_MEASUREMENT = re.compile(
    r"(?<![\w.])[+-]?\d+(?:[.,]\d+)*(?:\s*[/\u2013-]\s*\d+(?:[.,]\d+)*)?"
    r"\s*(?:%|[^\W\d_]+(?:/[^\W\d_]+)?)(?!\w)"
    r"|[$€£¥]\s*\d+(?:[.,]\d+)*",
    re.UNICODE,
)
_QUOTED = re.compile(
    r'"([^"\n]+)"|“([^”\n]+)”|\u2018([^\u2019\n]+)\u2019|(?<!\w)\'([^\'\n]+)\'(?!\w)'
)


def normalize(text: str) -> str:
    """Fold Unicode/case, trim surrounding punctuation and unify digit/letter spacing."""
    folded = " ".join(unicodedata.normalize("NFKC", text).casefold().split())
    folded = re.sub(r"(?<=\d)\s+(?=[^\W\d_]|%)|(?<=[^\W\d_])\s+(?=\d)", "", folded)
    return folded.strip(" .,!?:;\"'“”\u2018\u2019()[]{}。")


def texts(value: Any, *, keys: bool = True) -> Iterator[str]:
    """Text leaves and mapping keys: field names themselves can carry copied content."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, child in value.items():
            if keys and isinstance(key, str):
                yield key
            yield from texts(child, keys=keys)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from texts(child, keys=keys)


def _contains(text: str, token: str) -> bool:
    # Normalizing digit/letter spacing can join a measurement to adjacent prose.
    start = text.find(token)
    while start >= 0:
        end = start + len(token)
        if (
            not token[0].isalnum()
            or start == 0
            or not text[start - 1].isalnum()
            or (token[0].isdigit() and text[start - 1].isalpha())
        ) and (
            not token[-1].isalnum()
            or end == len(text)
            or not text[end].isalnum()
            or (token[-1].isdigit() and text[end].isalpha())
        ):
            return True
        start = text.find(token, start + 1)
    return False


@dataclass(frozen=True, slots=True)
class ContentIndex:
    """Fingerprints of the external entries actually shown to this Commander."""

    entries: tuple[tuple[str, frozenset[str]], ...]

    @classmethod
    def build(cls, entries: Sequence[Entry]) -> "ContentIndex":
        indexed = []
        for entry in entries:
            if not entry.active:
                continue
            tokens: set[str] = set()
            claim = normalize(entry.claim.text)
            if len(claim) >= 12:
                tokens.add(claim)
            # Only values are fingerprints; common field names are not sensitive facts.
            values = list(texts(entry.claim.data, keys=False))
            tokens.update(value for text in values if len(value := normalize(text)) >= 8)
            for text in (entry.claim.text, *values):
                tokens.update(normalize(m.group()) for m in _MEASUREMENT.finditer(text))
                for match in _QUOTED.finditer(text):
                    tokens.update(
                        value
                        for span in match.groups()
                        if span
                        if len(value := normalize(span)) >= 4
                    )
            if tokens:
                indexed.append((entry.entry_id, frozenset(tokens)))
        return cls(tuple(indexed))

    def copied_from(self, args: Mapping[str, Any], rationale: str = "") -> tuple[str, ...]:
        """Entry ids with exact copied content; never conflate separate outgoing fields."""
        outgoing = tuple(normalize(text) for text in (*texts(args), rationale))
        return tuple(
            entry_id
            for entry_id, tokens in self.entries
            if any(_contains(text, token) for text in outgoing for token in tokens)
        )

    def copied_args(self, args: Mapping[str, Any]) -> tuple[str, ...]:
        """The argument names whose own text copies a visible entry, in argument order."""
        return tuple(name for name, value in args.items() if self.copied_from({name: value}))
