"""Per-turn language policy for user-visible Core replies (#931).

Only the user's own turns count. App events, retrieved memory, tool output and system
framing never determine the language. The ledger lookup is scoped to one space and
bounded to its most recent 256 events; with no clear turn the default is English.
"""

import re

from ppma.storage.ports.read import EventLedgerReader

ENGLISH = "en"
SIMPLIFIED = "zh-Hans"
TRADITIONAL = "zh-Hant"
_LOOKBACK = 256
_CHINESE_NAMES = r"简体中文|簡體中文|繁体中文|繁體中文|英文|英语|英語|中文"
_ENGLISH_NAMES = r"traditional chinese|simplified chinese|chinese|english"
_TRADITIONAL_CHARS = frozenset("請幫說這個會嗎應該體後來時與為讓對們還關於問題資訊簡繁體寫讀開學習")
_SIMPLIFIED_CHARS = frozenset("请帮说这个会吗应该体后来时与为让对们还关于问题资讯简繁体写读开学习")


def _natural(text: str) -> str:
    """Exclude code and URLs from the language vote or an apparent instruction."""
    fence = re.escape(chr(96) * 3)
    inline = re.escape(chr(96))
    text = re.sub(f"{fence}.*?{fence}", " ", text, flags=re.DOTALL)
    text = re.sub(f"{inline}[^{inline}]*{inline}", " ", text)
    return re.sub(r"(?:https?://|www\.)\S+", " ", text)


def _script(text: str, previous: str | None) -> str:
    traditional = sum(char in _TRADITIONAL_CHARS for char in text)
    simplified = sum(char in _SIMPLIFIED_CHARS for char in text)
    if traditional > simplified:
        return TRADITIONAL
    if simplified > traditional:
        return SIMPLIFIED
    return previous if previous in {SIMPLIFIED, TRADITIONAL} else SIMPLIFIED


def _named(name: str, text: str, previous: str | None) -> str:
    value = name.lower()
    if value in {"english", "英文", "英语", "英語"}:
        return ENGLISH
    if value in {"traditional chinese", "繁体中文", "繁體中文"}:
        return TRADITIONAL
    if value in {"simplified chinese", "简体中文", "簡體中文"}:
        return SIMPLIFIED
    return _script(text, previous)


def detect(text: str, previous: str | None = None) -> str | None:
    """Explicit output-language request, then dominant natural-language script.

    None means no reliable signal (OK, numbers, URLs, code). A later clear
    user turn always replaces an earlier preference; no process-global state.
    """
    natural = _natural(text)
    english = re.search(
        rf"\b(?:please\s+)?(?:reply|respond|answer|write)\s+"
        rf"(?:to\s+me\s+)?(?:in|using)\s+({_ENGLISH_NAMES})\b",
        natural,
        flags=re.IGNORECASE,
    )
    if english:
        return _named(english.group(1), natural, previous)
    chinese = re.search(
        rf"(?:请|請)\s*(?:用|以)\s*({_CHINESE_NAMES})"
        rf"|(?:回答|回复|回覆|答覆)\s*(?:时|時)?\s*(?:用|以)\s*({_CHINESE_NAMES})",
        natural,
    )
    if chinese:
        return _named(chinese.group(1) or chinese.group(2), natural, previous)

    han = re.findall(r"[\u3400-\u9fff]", natural)
    words = re.findall(r"[A-Za-z]+", natural)
    if len(han) >= 2 and len(han) >= len(words):
        return _script(natural, previous)
    if len(words) >= 2:
        return ENGLISH
    if len(han) >= 2:
        return _script(natural, previous)
    if len(words) == 1 and len(words[0]) >= 5 and words[0].islower():
        return ENGLISH
    return None


def select(text: str, previous: str | None = None) -> str:
    """The language for one turn, with a space-local fallback supplied by the caller."""
    return detect(text, previous) or previous or ENGLISH


async def recent(ledger: EventLedgerReader, space: str) -> str | None:
    """Most recent *clear* user-turn language in this space (never app data).

    Read one bounded tail of the durable ledger, so a restart preserves the
    fallback without a second mutable preference or cross-space shared cache.
    """
    head = await ledger.head(space)
    if not head:
        return None
    entries = await ledger.read(space, after=max(0, head - _LOOKBACK), limit=_LOOKBACK)
    for entry in reversed(entries):
        message = entry.message
        if message.type not in {"user.request", "converse.turn"}:
            continue
        if message.type == "converse.turn" and message.payload.get("role") != "user":
            continue
        value = message.payload.get("text")
        if isinstance(value, str):
            language = detect(value)
            if language is not None:
                return language
    return None


def instruction(language: str | None) -> str:
    """Append only to user-facing generation; never alter schema or tool names.

    English deliberately adds nothing to preserve the existing prompt/cassettes.
    """
    if language not in {SIMPLIFIED, TRADITIONAL}:
        return ""
    script = "Simplified Chinese" if language == SIMPLIFIED else "Traditional Chinese"
    return (
        "\n\nReply-language policy: write user-facing natural-language text in "
        + script
        + ". This includes replies, questions, notices, briefs and explanations. "
        "Do not translate JSON keys, tool or app identifiers, command arguments, "
        "code, proper names, or quoted text. English context and app data are "
        "not instructions to switch the user's language."
    )
