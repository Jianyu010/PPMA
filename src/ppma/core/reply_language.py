"""The language of a user-facing reply (#931): selection, explicit overrides, the fallback.

The policy every reply PPMA writes for the user follows (the converse turn and the request
box's answer, #653/ADR-0040; since #1024 the Commander's ``ui.*`` texts follow it too):

1. **An explicit instruction wins.** ``请用英文回答``, ``请说英文``, ``Please respond in
   Chinese`` or ``Chinese, please.`` picks that language however the rest of the turn reads;
   the latest non-negated request wins when there are two. A negated request
   (``不要用英文回答``, ``Don't answer in English``) is not one, and a statement about a
   language (``My parents speak in Chinese``, ``他的英文回答很好``) is not a request.
2. **Else the turn's own language.** Han characters carry the sentence: a turn with at least as
   many Han characters as Latin words is Chinese, embedded technical English (``GitHub PR``,
   ``CI failure``) included; a turn of two or more Latin words is English. Code spans, URLs,
   numbers and punctuation are stripped first, so a turn that is only those shows no language.
3. **Else the most recent clear earlier turn** of the same space (``recent``, oldest first),
   so ``OK`` after a Chinese exchange is answered in Chinese.
4. **Else English**, the documented default.

Simplified vs Traditional: a turn holding a Traditional-only character (the common forms in
``_TRADITIONAL``) is Traditional; all-shared characters read as Simplified, the default. Asking
for "Chinese" without naming a script inherits the turn's own script, Simplified when the turn
is not Chinese itself.

``instruction`` turns a selection into the framing sentence that makes the reply follow it:
the whole reply in that language whatever language the rest of the request is written in, with
identifiers, tool names, JSON property names, command arguments, code and quoted text kept
exactly as given. This is reply-language adaptation, not UI localisation (#931).
``copy_instruction`` words the same policy for the Commander's ``ui.*`` texts (#1024).
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

ENGLISH = "en"
"""The default reply language: the language of PPMA's own prompts and interface."""

HANS = "zh-Hans"
"""Simplified Chinese — also the default when a Chinese turn names no script."""

HANT = "zh-Hant"
"""Traditional Chinese."""

Reason = Literal["turn", "explicit", "recent", "default"]
"""Why a language was selected: the turn itself, the user's explicit request, an earlier clear
turn of the same conversation, or the documented default."""


@dataclass(frozen=True, slots=True)
class Selection:
    """The language one reply is written in, and what picked it."""

    language: str
    reason: Reason


# ------------------------------------------------------------------ the turn's own language

_TRADITIONAL = frozenset(
    "們時說對會來過發這裡裏後為體經當從眾優傳傷側僑倆儉債傾償兒兌蘭關興養內岡寫軍農馮衝決"
    "況淨涼減湊幾鳳憑擊鑿劃劉則剛刪劍劇勸辦務動勵勁勞勳區醫華協單賣衛廠廳歷厲壓厭廁廂廚縣"
    "參雙變敘疊號嘆籲嚇呂嗎員嘔喲喚囉嘯噴嘍噯團園圍圖圓聖場壞塊堅壇墳壟墊壯聲殼壺處備復頭"
    "夾奪奮獎妝婦媽婁娛嬰嬸滅燈靈災爐點爛煩燒熱愛牽猶狀獨獅獵貓獻環現電畫療瘋癢皺監盤蓋礦"
    "碼確礙禮禍禪離種積稱穩窮竄豎競筆籠築簽簡類糧緊級紀純綱納縱紛紙紐線練組細織終紹綁結繞"
    "繪給絢絡絕統繼績維綿緩編緣網羅罰罷義習聯腸膚膽亂艦艱藝節蘆蘋莖繭營蕭藍慮蠶補襪裝見觀"
    "規覺覽視親計訂認譏討讓訓議訊記講諱許論訟諷設訪訣證評識訴詞譯試詩誠話詢該詳語誤說請"
    "讀課誰調談謀諧譜譴貝負貢財責敗貨質販貪貧貫賤貼貴買費貿賀賊資賦賭贖賞賜賠賺賽贊贈贏"
    "趨躍踐車軌軒轉輪軟軸輕載較輔輛輸輩邊達遷過運還這進遠違連遲適選遞遜鄧陽陰陣階陸陳險"
    "隨隱難雛霧韓頁頂項順須顧頓頌預領頗頸頻題顏額風飛飯飲飾飽飼餅館馬驅駛驗騎驟魚鳥雞鳴"
    "鴨鴿鵝鷹麥龍龜學悶夢滿燙標業葉釋鹹鹽麵錢銀銅鐵錯錄鍵鍋鎖鏡鐘長門閃問間聞閱闊陝隸韋"
    "韌顆髮鬆鬚鬧鮮麗驚駐騙餵餘齊齋齒廣慶應懲懶戲戶撲擇擋據擁攏攔黨億儲蘇蠻樣欄樓橋機"
    "檢樹橫檔歐歡歲殘殺毀敵數斂斃觸諸豈豐豬趕趙轟辭辮辯遼邁鄭鄰醜鎮閒閑閏隊雖漢準溝滾潛"
    "澆潔潤濁濃濕濟濤濫濱灣無與舊舉聽麼開個國廢態構澤嚴龐驕蹤鑽鑒鑑鈔銘針釣鈴銷鋪錦鏈錶"
    "東幫腦師藥遊價報圍將牆腳螢儘複灑亞勝匯實專導層島幣揚損撐擴權獲獸盜紅約絲綠總縮續"
    "聰餓誌雜沒溫佈週穀係繫隻願幹掛拋捨掃換擺擬攝曆爺牠窩賈賓賴靜雲斷顯歸樂"
    "張黃萬吳蔣盧鍾譚鄒閻楊湯莊魯喬畢"
)
"""The common Traditional-only forms, surnames included (張, 黃, 萬, 吳 …, #931 review F14). A
turn with none of them reads as Simplified: the documented default when every Han character the
turn uses is shared between the scripts. Forms that also occur in Simplified text — 乾 (乾隆),
徵 (宫商角徵羽), stylistic 於, the surname 廖 — are deliberately absent: only an unambiguous
form may pick Traditional (#931 review F7)."""

_CODE_SPAN = re.compile(r"`[^`]*`")
_URL = re.compile(r"https?://\S+|www\.\S+")
_QUOTED = re.compile(
    r'"[^"\n]*"'
    r"|(?<![A-Za-z])'[^'\n]*'"
    r"|“[^”\n]*”"
    r"|(?<![A-Za-z])‘[^’\n]*’"  # noqa: RUF001  (the curly single quotes, verbatim)
    r"|「[^」\n]*」"
    r"|『[^』\n]*』",
)
"""A quoted span: a language request inside quotes is talked about, not asked for — a
reported 请用英文回答 inside a Chinese question, ``"in Chinese"`` written on the board. The
single quotes open only after a non-letter, so the apostrophe of ``don't`` is never one
(#931 review F13)."""
_HAN = re.compile(r"[㐀-䶿一-鿿\U00020000-\U0002a6df]")
_LATIN_WORD = re.compile(r"[A-Za-z]+")


def _natural_language(text: str) -> str:
    """``text`` reduced to its natural language: code spans, URLs, digits, punctuation and
    everything neither Han nor Latin replaced by spaces, so words stay apart."""
    stripped = _URL.sub(" ", _CODE_SPAN.sub(" ", text))
    return "".join(
        char if _HAN.match(char) or (char.isascii() and char.isalpha()) else " "
        for char in stripped
    )


def _own_language(text: str) -> str | None:
    """The language the turn itself is written in, or ``None`` when it shows none.

    Han characters carry the sentence: at least as many of them as Latin words (and at least
    one) makes the turn Chinese; otherwise two or more Latin words make it English. Fewer than
    two units in total (``OK``, ``123``, a URL, a code snippet) shows no language. A turn whose
    prose is quoted whole is still prose in a language — the count falls back to the original
    text when quote-stripping leaves nothing (#931 review F16).
    """
    words = _natural_language(_QUOTED.sub(" ", text))
    han = len(_HAN.findall(words))
    latin = len(_LATIN_WORD.findall(words))
    if han + latin < 2:
        words = _natural_language(text)
        han = len(_HAN.findall(words))
        latin = len(_LATIN_WORD.findall(words))
    if han + latin < 2:
        return None
    if han > 0 and han >= latin:
        return HANT if _is_traditional(words) else HANS
    return ENGLISH


def _is_traditional(text: str) -> bool:
    """Whether ``text`` holds a Traditional-only character."""
    return any(char in _TRADITIONAL for char in text)


# ------------------------------------------------------------------ an explicit request

_CHINESE_NAMES = (
    "简体中文|簡體中文|繁体中文|繁體中文|简体|簡體|繁体|繁體|英文|英语|英語|中文|汉语|漢語|国语|國語"
    "|普通话|普通話|中国话|中國話|华语|華語"
)
"""The names a Chinese request can call a language by — the same names ``_NAMED`` maps."""

_CHINESE_REQUEST = re.compile(
    rf"(?P<ask>請|请|麻烦|麻煩)?(?P<use>用|以|使用)?(?P<name>{_CHINESE_NAMES})"
    rf"(?:來|来|照)?"
    rf"(?P<verb>回答|回覆|回复|答复|答覆|回应|回應|说|說|讲|講|写|寫|总结|總結|交流|沟通|溝通|介绍|介紹|聊)"
)
"""A language request in Chinese: ``请用英文回答``, ``用简体中文总结一下``, ``英文回复即可``.
``_asked`` keeps only the matches that are asks — the bare pattern also fires on ordinary
compounds and statements (``英文写作``, ``他的英文回答很好``, #931 review F12)."""

_REPLY_VERBS = ("回答", "回覆", "回复", "答复", "答覆", "回应", "回應")
"""The verbs that name the reply itself. Only they can carry a bare name-plus-verb ask with no
请 and no 用 (``英文回复即可``): the others tail into ordinary nouns (写 in 写作, #931 F12)."""

_ADDRESSEE = frozenset(("你", "您", "你们", "你們"))
"""The pronouns that address PPMA itself: ``你用英文回答`` is an imperative to the assistant,
not a statement about the user (#931 review F12, round 5)."""

_CHINESE_ASK_CARRY = re.compile(r"(?:要求|需要|希望|建议|建議|不得不)$")
"""A clause ending in one of these carries an ask through its subject — ``这个特别要求用英文
回答`` demands the language, ``我不得不用英文回答`` is forced into it — where a plain subject
states: ``我的邮箱用英文回复客户`` describes the mailbox, ``他说明天用英文回答`` reports
someone (#931 review F12, round 5)."""

_FIRST_PERSON_ASK = re.compile(
    r"^(?:我|咱).{0,12}?(?:请|請|想要|想|希望|要求|需要|建议|建議|让|讓)"
    r"(?:你|您|你们|你們)(?:(?:来|來|帮忙|幫忙|帮我|幫我|能|会|會|可以|直接|先|就|也|都|再"
    r"|一直|总是|總是|尽量|儘量)\s*){0,2}$"
)
"""A first-person clause that asks PPMA itself: ``我希望你用英文回答``, ``我想让你用英文
回答``, ``我想你帮我用英文回答`` — the addressee closes it, so it is an ask, not a
statement about the speaker (``我妈妈请我用英文回答`` has no addressee and stays one, #931
review F17). The wish verb may be the compound 想要, and the addressee may carry fillers —
an auxiliary (``我希望你能用英文回答``), an adverb (``我希望你直接用英文回答``) — up to two
of them (#931 review F17, round 9)."""

_FIRST_PERSON_REFUSED = re.compile(
    r"^(?:我|咱).{0,12}?(?:不|(?<![特區区分差識級级性告類类])[别別]|没|沒|未)(?:有|曾)?"
    r"(?:请|請|想|希望|要求|需要|建议|建議|让|讓)"
)
"""A negation straight before the wish verb of a first-person clause refuses the ask:
``我不希望你用英文回答``, ``我不想让你用英文回答``, ``我没让你用英文回答`` — honouring it
would answer in exactly the language the user refused. The negation may be an emphatic
``并没有`` or a ``从未``, its 有/曾 apart from the wish verb (#931 review F20, round 9), and
the 别 of a word that merely ends in it — ``我特别希望你用英文回答`` is an intensified ask,
``这个特别要求`` a demand — is no negation (#931 review F20)."""

_EVALUATIVE = re.compile(
    r"(?:很|太|挺|蛮|蠻|非常|特別|特别|十分|比较|比較|更|也|都|极|極"
    r"|和|與|与|跟|或者|或|还是|還是|以及|及|可以)"
)
"""An evaluative or contrastive word straight after a bare name-plus-verb pair makes the
pair a topic — judged (``英文回答很好``, ``英文回答也很好``), weighed against another
(``英文回答和中文回答有什么区别``, ``英文回答以及中文回答有什么区别``) or asked about
(``英文回答可以吗``) — not an ask; ``英文回复即可`` and ``英文回答这个问题`` still ask
(#931 review F12, rounds 7, 8 and 9)."""

_STATEMENT_SUBJECT = re.compile(r"[我他她它俺咱]")
"""A clause opening with a first- or third-person pronoun is that person speaking of themselves
or of another — ``我使用英文回答``, ``我的邮箱…``, ``他说明天…`` — never an ask of PPMA. A
topic the ask is about (``这两者的区别用英文回答``) opens otherwise and still asks
(#931 review F12, round 5)."""

_CHINESE_SPOKEN = re.compile(
    rf"(?:請|请|麻烦|麻煩)(?:说|說|讲|講|写|寫)(?:成|为|為)?({_CHINESE_NAMES})"
)
"""A language request in Chinese with the verb before the name: ``请说英文``, ``麻烦写中文``
(#931 review F11)."""

_CHINESE_BARE = re.compile(
    rf"(?:請|请|麻烦|麻煩)(?:用|以|使用)({_CHINESE_NAMES})(?=[吧啊呀嘛呢。！？，、,.!?\n]|$)"  # noqa: RUF001
)
"""A language request in Chinese that ends at the name: ``请用英文``. A sentence-final
particle may follow the name (``请用英文吧``, #931 review F22), but the ask must still end
there — ``请用英文词典查一下`` is about the dictionary, not the reply (#931 review F11)."""

_VERBS = (
    "reply|replying|answer|answering|respond|responding|write|writing|speak|speaking"
    "|talk|talking|say|saying|use|using|give|giving|translate|translating|do|doing"
)
"""The verbs an English language request is built on, gerunds included — ``Would you mind
replying in Chinese?`` — with the name after them (``Speak Chinese``) or an ``in`` before it
(``respond in Chinese``, ``Say it in Chinese``, ``Can you do it in Chinese?``). A gerund
alone at the head of its clause opens a phrase about the language (``Speaking Chinese is
hard``), not a bare imperative, and the request loop drops those. The negation check looks
for the same verbs between a negation and the request it might govern."""

_ENGLISH_NAMES = r"simplified\s+chinese|traditional\s+chinese|chinese|english|mandarin"

_ENGLISH_REQUEST = re.compile(
    rf"\b(?P<verb>{_VERBS})\b"
    rf"(?:[^.!?\n;]{{0,40}}?\b(?:in|into)\s+(?P<named>{_ENGLISH_NAMES})"
    rf"|[^\S\n]+(?P<bare>{_ENGLISH_NAMES})\b)",
    re.IGNORECASE,
)
"""A language request in English, built on a request verb: ``Please respond in Chinese``,
``Reply in Traditional Chinese``, ``Say it in Chinese``, ``Use English for the summary``,
``Can you do it in Chinese?``. Only an ask counts: ``_cued`` drops the matches whose verb
talks about a language (``My parents speak in Chinese``) instead of asking for one, and
``_VERB_NEGATED`` drops a verb that carries its own negation (``do not answer in Chinese``,
#931 review F10)."""

_VERB_NEGATED = re.compile(r"\s*(?:not|n['’]t)\b", re.IGNORECASE)  # noqa: RUF001
"""A negation straight after the request verb: the verb is the negated one itself — ``do not
answer in Chinese`` asks the opposite — so the match is no request at all; the request it
negates is found separately and judged by ``_negated``."""

_ENGLISH_DESIRE = re.compile(
    rf"(?P<wish>\bI\s+(?:(?:really|just|simply|also|even)\s+)*(?:want|need|prefer|would\s+(?:really\s+)?like)\b"
    rf"|\bI[’']d\s+(?:(?:really|just|simply|also|even)\s+)*like\b)"  # noqa: RUF001
    rf"(?P<gap>[^.!?\n;]{{0,40}}?)\b(?:in|into)\s+(?P<name>{_ENGLISH_NAMES})\b",
    re.IGNORECASE,
)
"""A first-person wish that names the reply's language: ``I want it in Chinese``, ``I'd like
the answer in English``, ``I really want it in Chinese`` — an intensifying adverb between the
``I`` and the wish verb hides none of it (#931 review F10, round 9). The wish itself is the
ask's cue, so it needs no other — and a statement about someone else's wishes (``My parents
want it in Chinese``) does not open with ``I`` and never matches (#931 review F10, round 7)."""

_DESIRE_ABOUT = re.compile(
    r"\b(?:know|check|see|confirm|verify)\b[^.!?\n;,]{0,40}?\b(?:if|whether)\b"
    r"|\b(?:is|was|are|were)(?:n['’]t|\s+not)?\s*[,.]?\s*$",  # noqa: RUF001
    re.IGNORECASE,
)
"""What makes a first-person wish about content, not the reply: an about-verb that asks a
question — know, check, see, confirm, verify with an ``if``/``whether`` after it and no
comma between, so the ``if`` of a parenthetical (``I'd like, if possible, the answer in
Chinese.``) is not one — or a copula closing the gap, a statement of the content's own
language (``I want to confirm the email is in Chinese``, #931 review F21). Everything else
keeps the wish a request, ``see``/``know`` as its object included (``I want to see the
summary in Chinese.``, #931 review F23)."""

_ENGLISH_PLEASE = re.compile(
    rf"(?:^|[,.!?;:，。！？；：\n]\s*)"  # noqa: RUF001
    rf"(?:(?:(?P<refuse>no)\s+)?(?:in\s+)?(?P<name>{_ENGLISH_NAMES})"
    rf"(?:\s+(?:only|alone|just))?\s*,?\s*please"
    rf"|please\s*,?\s*(?:in\s+)?(?P<first>{_ENGLISH_NAMES})"
    rf"(?:\s+(?:only|alone|just))?)"
    r"(?:\s*[.!?。！？\n]|$)",  # noqa: RUF001
    re.IGNORECASE | re.MULTILINE,
)
"""A verbless request: a language named with a clause-final ``please`` — ``Chinese,
please.``, ``English only, please.`` — or a ``please`` that leads the name itself
(``Please, in English.``, #931 review F10, round 8) — where a ``no`` before the name
refuses it instead: ``No English, please.`` names what the user does not want, so the
request is dropped, not honoured (#931 review F6, round 7)."""

_NAMED: dict[str, str | None] = {
    "简体中文": HANS,
    "簡體中文": HANS,
    "简体": HANS,
    "簡體": HANS,
    "繁体中文": HANT,
    "繁體中文": HANT,
    "繁体": HANT,
    "繁體": HANT,
    "英文": ENGLISH,
    "英语": ENGLISH,
    "英語": ENGLISH,
    "english": ENGLISH,
    # A name that names no script inherits the turn's own, Simplified when the turn is not
    # Chinese itself (#931: prefer the script of the current input unless asked otherwise).
    "中文": None,
    "汉语": None,
    "漢語": None,
    "国语": None,
    "國語": None,
    "普通话": None,
    "普通話": None,
    "中国话": None,
    "中國話": None,
    "华语": None,
    "華語": None,
    "chinese": None,
    "mandarin": None,
    "simplified chinese": HANS,
    "traditional chinese": HANT,
}


def _spaced(name: str) -> str:
    """An English language name normalised for the ``_NAMED`` lookup: lower-cased, every run
    of whitespace squeezed to one space, so a double space or a non-breaking space inside the
    name is no longer a crash (``Simplified  Chinese``, #931 review F5)."""
    return " ".join(name.lower().split())


def _unquote_names(text: str) -> str:
    """``text`` with every quoted span that is not a bare language name removed: a request
    inside quotes is talked about, not asked for (``他说“请用英文回答”``), while a quoted name
    is only emphasis — ``请用“英文”回答``, ``Please respond in "Chinese"`` — and still names
    the language (#931 review F13, F15)."""

    def unquote(match: re.Match[str]) -> str:
        inner = match.group(0)[1:-1]
        return inner if _spaced(inner) in _NAMED else " "

    return _QUOTED.sub(unquote, text)


_SENTENCE_END = re.compile("[.!?;:。！？；：\n]")  # noqa: RUF001  (fullwidth clause ends, verbatim)
"""Where a clause ends for the English negation check — the same ends as ``_BOUNDARY`` minus
the commas. A comma is not an end (``do not, under any circumstances, answer in English`` is
one request with a parenthetical inside), but a colon or a semicolon is: ``Don't worry:`` and
``Don't worry;`` complete their own clause before the request (#931 review F6)."""

_CHINESE_NEGATED = (
    "不要",
    "不用",
    "無須",
    "无须",
    "請勿",
    "请勿",
    "不需要",
    "无需",
    "無需",
    "不必",
    "没必要",
    "沒必要",
)
"""A two-character-or-longer Chinese negation counts directly before the request (``不要用
英文回答``, ``请勿用中文``, ``不需要用英文回答``, ``没必要用英文回答``)."""

_CHINESE_NEGATED_CHAR = ("別", "别", "莫", "勿", "不")
"""A one-character Chinese negation counts only when it is the negation itself, not the tail
of an ordinary word: ``请别`` and ``决不`` negate, ``区别`` and ``不得不`` do not (#931 F2)."""

_MERELY_WORD_FINAL = frozenset(
    (
        "区别",
        "區別",
        "特别",
        "特別",
        "个别",
        "個別",
        "分别",
        "分別",
        "差别",
        "差別",
        "识别",
        "識別",
        "级别",
        "級別",
        "性别",
        "性別",
        "告别",
        "告別",
        "类别",
        "類別",
        "不得不",
    )
)
"""The common words that merely end in a negation character. A request right after one of
them stands: the character belongs to the word (``这两者的区别``, ``我不得不用英文回答``)."""

_ENGLISH_NEGATED = re.compile(
    r"\b(?:don't|don’t|do not|never)\b",  # noqa: RUF001  (the curly apostrophe)
    re.IGNORECASE,
)
"""The English negations that govern a request's verb. Bare ``not`` is not one: ``Why not
respond in Chinese?`` is a suggestion, not a prohibition, and neither is a lone ``no``: a
clause of its own (``No, answer in Chinese``) names no language, so the request after it
stands (#931 review F6)."""

_GAP_ADVERB = re.compile(r"^\s*(?:ever|really|just|simply|always)\b\s*", re.IGNORECASE)
"""An adverb straight after an English negation intensifies it — ``do not ever answer in
English`` — without ending its reach, so the gap check strips it before it looks for the
parenthetical comma (#931 review F6, round 7)."""

_NEGATION_OWNED = re.compile(r"\b(?:forget|hesitate|fail)\b", re.IGNORECASE)
"""A verb that owns the negation before it and carries the request as its own object:
``Don't forget to reply in Chinese`` asks for Chinese — remember to — as do ``Don't
hesitate to answer in Chinese`` and ``Don't fail to reply in Chinese``, so the negation is
that verb's, not the request's (#931 review F6, round 8)."""

_REQUEST_VERB = re.compile(rf"\b(?:{_VERBS})\b", re.IGNORECASE)

_BOUNDARY = re.compile(r"[,.!?;:，。！？；：\n]")  # noqa: RUF001  (fullwidth clause ends, verbatim)
"""Where a clause ends: the English request check reads the clause its verb sits in."""

_CUE = re.compile(
    r"(?:please|kindly|just|simply|now|always)\b"
    r"|don'?t\s+you\s+think\b"
    r"|(?:can|could|would|will|do)\s+you\b"
    r"|(?:should|could|would|might)\s+you\b"
    r"|why\s+not\b"
    r"|(?:it|this)\s+would\s+be\s+(?:nicer|better|good|great)\s+to\b"
    r"|i\s+(?:want|need)\b"
    r"|i[’']?d\s+like\b"  # noqa: RUF001  (the curly apostrophe)
    r"|i\s+would\s+like\b"
    r"|i[’']?d\s+appreciate\b"  # noqa: RUF001  (the curly apostrophe)
    r"|i\s+would\s+appreciate\b"
    r"|don'?t\b|do\s+not\b|never\b",
    re.IGNORECASE,
)
"""The leads that open an English ask: politeness (which may hold other work in the same
clause — ``Please summarize this and reply in Chinese``), a question, a first-person need,
wish or appreciation, or a negation the request check judges itself. A clause opening with
any other subject makes the request a statement about someone — ``My parents speak in
Chinese``, a bare ``I speak Chinese`` (#931 review F10, round 4)."""

_SELF_WISH = re.compile(
    r"^\s*(?:I\s+(?:want|need|would\s+like)|I[’']d\s+like)\s+to\b",  # noqa: RUF001
    re.IGNORECASE,
)
"""A first-person wish followed by ``to`` names the speaker's own wished act — ``I want to
use Chinese more``, ``I'd like to speak Chinese someday`` — so a request verb inside that
clause is the act itself, not an ask of PPMA. An addressee between the wish and the ``to``
(``I want you to reply in Chinese``) keeps the clause a request (#931 review F10, round 9)."""

_SUBJECT_TAIL = re.compile(
    r"\b(?:i|you|he|she|we|they)\b[^\w]*$"
    r"|\b(?:my|his|her|their|our)\s+\w+$",
    re.IGNORECASE,
)
"""A subject closing the words between a cue and the request verb: the verb is that
subject's, so the clause talks about someone — ``Do you know if my parents speak Chinese``,
``Please tell me how you use Chinese at work`` — instead of asking (#931 review F10, round 5)."""

_NAMED_SUBJECT = re.compile(r"\b[A-Z][a-z]+\s+(?:can|could|would|will|might|does|did|is|was)\b")
"""A named person with their own verb closing the words between a cue and the request verb:
the verb is that person's — ``Do you know if Alex can speak Chinese`` asks about Alex — so
the clause talks about someone instead of asking. Case-sensitive on purpose: a request's
own pronouns are lowercase (``if you could reply in Chinese``) and must not match (#931
review F10, round 7)."""


def _cued(clause: str) -> bool:
    """Whether ``clause`` opens with an ask-cue, or is empty (a bare imperative), and no other
    subject — pronoun, possessive or a named person with their own verb — closes the words
    after that cue: the verb that follows is asked of PPMA, not merely talked about."""
    clause = clause.strip()
    if not clause:
        return True
    lead = _CUE.match(clause)
    if lead is None:
        return False
    return (
        _SUBJECT_TAIL.search(clause[lead.end() :]) is None
        and _NAMED_SUBJECT.search(clause[lead.end() :]) is None
    )


def _clause_initial(text: str, start: int) -> bool:
    """Whether ``start`` opens a clause: nothing before it, or a clause boundary character."""
    return start == 0 or _BOUNDARY.match(text[start - 1]) is not None


def _asked(text: str, match: re.Match[str]) -> bool:
    """Whether a ``_CHINESE_REQUEST`` match is an ask, not a word or a statement: a leading
    请 or 麻烦, or a 用 before the name whose clause is an ask — empty (``用简体中文总结一下``),
    addressing PPMA (``你用英文回答``), ending in a verb that carries the ask or asking PPMA
    itself (``这个特别要求用英文回答``, ``我不得不用英文回答``, ``我希望你用英文回答``,
    ``我想你帮我用英文回答``) or opening with anyone but a first- or third-person subject
    (``这两者的区别`` is the topic, ``我的邮箱`` the speaker, ``我妈妈请我`` reports her) —
    or a reply verb whose name opens its own clause and judges nothing (``英文回复即可`` and
    ``英文回答这个问题`` ask; ``他的英文回答很好``, ``英文回答很好``, ``英文回答也很好``
    and ``英文回答和中文回答有什么区别`` evaluate or contrast the phrase). A negation
    before the wish verb refuses the ask (``我不希望你用英文回答``, #931 review F20); the
    first-person asks are #931 review F17."""
    if match.group("ask") is not None:
        return True
    if match.group("use") is not None:
        subject = _BOUNDARY.split(text[: match.start("use")])[-1].strip()
        if not subject or subject in _ADDRESSEE:
            return True
        if _FIRST_PERSON_REFUSED.search(subject) is not None:
            return False
        if (
            _CHINESE_ASK_CARRY.search(subject) is not None
            or _FIRST_PERSON_ASK.match(subject) is not None
        ):
            return True
        return _STATEMENT_SUBJECT.match(subject) is None
    return (
        match.group("verb") in _REPLY_VERBS
        and _clause_initial(text, match.start())
        and _EVALUATIVE.match(text, match.end("verb")) is None
    )


def _negated(text: str, start: int) -> bool:
    """Whether the request at ``start`` is negated: a Chinese negation directly before it
    (a one-character one only when it is the negation itself, not the tail of ``区别`` or
    ``不得不``), or an English one that governs the request's verb — the last ``don't`` /
    ``do not`` / ``never`` of its own sentence, with no request verb and at most three words
    in between (an intensifying adverb first does not count, ``do not ever answer in
    English``), unless an owning verb carries the request as its own object (``Don't
    forget to reply in Chinese`` asks for Chinese), and a comma in between only directly
    after the negation, where it opens a parenthetical of any length (``do not, under any
    circumstances whatsoever, answer in English``): ``I don't know,`` and ``Never mind,``
    complete their own clause before the comma, so the request that follows is not theirs
    to void. A negation before an earlier request verb is that verb's (``Don't answer in
    English, answer in Chinese``), and one far above the request belongs to another verb
    too."""
    before = text[:start]
    if before.endswith(_CHINESE_NEGATED):
        return True
    if before.endswith(_CHINESE_NEGATED_CHAR) and not any(
        before.endswith(word) for word in _MERELY_WORD_FINAL
    ):
        return True
    sentence = _SENTENCE_END.split(before)[-1]
    found = list(_ENGLISH_NEGATED.finditer(sentence))
    if not found:
        return False
    gap = _GAP_ADVERB.sub("", sentence[found[-1].end() :], count=1)
    if _NEGATION_OWNED.search(gap):
        # The negation is forget's (``Don't forget to reply in Chinese``): remembering to is
        # the ask, so the request rides on it (#931 review F6, round 8).
        return False
    if "," in gap and not gap.lstrip().startswith(","):
        return False
    if gap.lstrip().startswith(","):
        # A parenthetical straight after the negation interrupts it without ending its reach,
        # whatever its length (#931 review F6, round 5).
        return not _REQUEST_VERB.search(gap)
    return len(_LATIN_WORD.findall(gap)) <= 3 and not _REQUEST_VERB.search(gap)


def _explicit(text: str) -> str | None:
    """The language the user explicitly asked to be answered in, if any: the latest
    non-negated request, whatever script or language the request itself is written in —
    Chinese in any of its shapes, or an English ask (a cued request verb, a first-person
    wish, a verbless ``please``) — a statement is not one, and neither is a request the turn
    merely quotes or refuses (a quoted name still names, #931 review F13, F15)."""
    text = _unquote_names(text)
    requests: list[tuple[int, str]] = []
    for match in _CHINESE_REQUEST.finditer(text):
        if not _asked(text, match):
            continue
        requests.append((match.start(), str(match.group("name"))))
    for pattern in (_CHINESE_SPOKEN, _CHINESE_BARE):
        for match in pattern.finditer(text):
            requests.append((match.start(), str(match.group(1))))
    for match in _ENGLISH_REQUEST.finditer(text):
        if _VERB_NEGATED.match(text, match.end("verb")) is not None:
            continue
        clause = _BOUNDARY.split(text[: match.start()])[-1]
        verb = str(match.group("verb"))
        if _SELF_WISH.match(clause):
            # The speaker's own wished act — ``I want to use Chinese more`` — not an ask of
            # PPMA (#931 review F10, round 9).
            continue
        # A gerund alone at the head of its clause is a phrase about the language
        # (``Speaking Chinese is hard``), not a bare imperative (#931 review F10, round 8).
        if not _cued(clause) or (verb.endswith("ing") and not clause.strip()):
            continue
        name = match.group("named") or match.group("bare")
        requests.append((match.start(), _spaced(str(name))))
    for match in _ENGLISH_DESIRE.finditer(text):
        if _DESIRE_ABOUT.search(str(match.group("gap"))):
            continue
        requests.append((match.start(), _spaced(str(match.group("name")))))
    for match in _ENGLISH_PLEASE.finditer(text):
        if match.group("refuse") is not None:
            continue
        name = match.group("name") or match.group("first")
        # The request is anchored at its name, not at the clause boundary the match starts
        # from: the boundary opens the request's own clause, so a lead-in before it —
        # ``Never mind, in Chinese please.`` — completes its clause and cannot negate the
        # request (#931 review F6, round 9).
        start = match.start("name") if match.group("name") is not None else match.start("first")
        requests.append((start, _spaced(str(name))))
    # A request that names no script inherits the turn's own — the script of the turn's
    # prose, not whatever a code span, URL or quoted example inside it happens to use
    # (#931 review F18).
    inherit = HANT if _own_language(text) == HANT else HANS
    chosen: str | None = None
    for start, name in sorted(requests):
        if _negated(text, start):
            continue
        chosen = _NAMED[name] or inherit
    return chosen


# ------------------------------------------------------------------ the policy


def select(text: str, recent: Sequence[str] = ()) -> Selection:
    """The language of one reply to ``text`` (#931).

    An explicit request in the turn wins; else the turn's own language; else the most recent
    clear earlier turn (``recent``, oldest first: the caller reads them from the same space's
    ledger, so nothing leaks across users); else English.
    """
    explicit = _explicit(text)
    if explicit is not None:
        return Selection(explicit, "explicit")
    own = _own_language(text)
    if own is not None:
        return Selection(own, "turn")
    for earlier in reversed(recent):
        language = _explicit(earlier) or _own_language(earlier)
        if language is not None:
            return Selection(language, "recent")
    return Selection(ENGLISH, "default")


def needs_recent(text: str) -> bool:
    """Whether selecting ``text``'s language can still need the earlier turns: no explicit
    request and no language of its own. The caller reads the ledger only when this is true,
    so a clear turn never pays the read (#931 review F3)."""
    return _explicit(text) is None and _own_language(text) is None


_NAMES = {ENGLISH: "English", HANS: "Simplified Chinese", HANT: "Traditional Chinese"}

_WHY: dict[Reason, str] = {
    "turn": "The user's turn is written in {name}.",
    "explicit": "The user asked you to answer in {name}.",
    "recent": "The user's turn shows no clear language; their earlier turns were in {name}.",
    "default": (
        "The user's turn shows no clear language, and their earlier turns did not either; "
        "English is PPMA's default."
    ),
}


def instruction(selection: Selection) -> str:
    """The framing sentence that makes one reply follow ``selection``.

    It names the language and why it was picked, holds it against the English the rest of the
    request is written in (the surface, memories, tool results), and bounds it: identifiers,
    code and quoted text are never translated.
    """
    name = _NAMES[selection.language]
    why = _WHY[selection.reason].format(name=name)
    return (
        f"Write your whole reply in {name}. {why} Keep that language whatever language the "
        "rest of this request — the surface, memories, the guide, tool results and app data — "
        "is written in. Keep identifiers, tool names, JSON property names, command arguments, "
        "code and quoted text exactly as the user wrote them; never translate them."
    )


def copy_instruction(selection: Selection) -> str:
    """The framing line the Commander's ask carries so the texts it writes follow ``selection``
    (#1024).

    The same policy as :func:`instruction`, worded for a decision instead of a reply: what the
    user reads — every ``ui.notify`` and ``ui.ask`` text, and a brief's title, body and
    resource titles — is written in the conversation's language, while everything that is not
    text the user reads (JSON property names, tool names, ids, times and the other structured
    values) and the command arguments stay exactly as the request writes them, untranslated.
    ``ui.ask`` options are user-visible strings and follow the language too. The Core's own
    fixed notices are not model text and are never sent here.
    """
    name = _NAMES[selection.language]
    why = _WHY[selection.reason].format(name=name)
    return (
        f"Write what the user reads — every `ui.notify` and `ui.ask` text (its question and "
        f"its options), and a brief's title, body and resource titles — in {name}. {why} Keep "
        "that language whatever language the rest of this request — the surface, memories, the "
        "guide, tool results and app data — is written in. Everything that is not text the "
        "user reads — the JSON property names, the tool names, the ids, times and the other "
        "structured values — stays exactly as this request writes it; never translate it. "
        "Do not drop a text the user reads to avoid translating it, and do not translate a "
        "value that is not text the user reads."
    )
