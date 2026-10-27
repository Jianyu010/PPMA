"""The language of a user-facing reply (#931): selection, explicit overrides, the fallback.

The policy itself is documented in ``ppma.core.reply_language``: the language of the turn's own
natural-language text wins, an explicit instruction from the user overrides it, and a turn that
shows no clear language falls back to the most recent clear turn, then English.
"""

import pytest

from ppma.core.reply_language import (
    ENGLISH,
    HANS,
    HANT,
    Selection,
    copy_instruction,
    instruction,
    needs_recent,
    select,
)


def test_a_simplified_chinese_turn_selects_simplified_chinese() -> None:
    assert select("你好，帮我总结一下今天的待办事项。") == Selection(HANS, "turn")  # noqa: RUF001


def test_a_traditional_chinese_turn_selects_traditional_chinese() -> None:
    assert select("請幫我整理明天的行程。") == Selection(HANT, "turn")


def test_an_english_turn_selects_english() -> None:
    assert select("What do I need to do tomorrow?") == Selection(ENGLISH, "turn")


def test_a_chinese_turn_with_no_telling_character_defaults_to_simplified() -> None:
    # Every character is shared between the scripts: the documented default is Simplified.
    assert select("我是好人") == Selection(HANS, "turn")


def test_an_explicit_chinese_request_for_english_wins() -> None:
    assert select("请用英文回答：我今天有哪些任务？") == Selection(  # noqa: RUF001
        ENGLISH, "explicit"
    )


def test_an_explicit_english_request_for_chinese_wins() -> None:
    assert select("Please respond in Chinese: what changed today?") == Selection(HANS, "explicit")


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("Reply in Traditional Chinese, thanks", HANT),
        ("請用繁體中文回答", HANT),
        ("用简体中文总结一下", HANS),
        ("英文回复即可", ENGLISH),
    ],
)
def test_more_explicit_request_shapes_are_honoured(text: str, language: str) -> None:
    assert select(text) == Selection(language, "explicit")


def test_the_latest_explicit_request_wins_when_there_are_two() -> None:
    assert select("先用中文总结，然后请用英文回答") == Selection(ENGLISH, "explicit")  # noqa: RUF001


def test_a_request_for_chinese_without_a_script_inherits_the_turns_script() -> None:
    # "Chinese" names no script: it follows the script of the turn itself (#931 rule 4), and a
    # turn that is not Chinese defaults to Simplified.
    assert select("請用中文回答") == Selection(HANT, "explicit")
    assert select("请用中文回答") == Selection(HANS, "explicit")


def test_a_negated_request_is_not_an_override() -> None:
    # "不要用英文回答" asks the opposite; without the negation guard this reads as an
    # English override (the request itself matches: the guard is what drops it).
    assert select("不要用英文回答") == Selection(HANS, "turn")
    assert select("Don't answer in English tomorrow") == Selection(ENGLISH, "turn")


def test_a_negation_in_an_earlier_comma_clause_does_not_void_a_later_request() -> None:
    """#931 review F1: a negation that belongs to an earlier request never voids a later
    one — "the latest non-negated request wins"."""
    assert select("不要用中文回答，用英文回答") == Selection(ENGLISH, "explicit")  # noqa: RUF001
    assert select("Don't answer in English, answer in Chinese") == Selection(HANS, "explicit")


def test_a_negation_separated_from_the_request_by_a_parenthetical_still_negates() -> None:
    """#931 review F6: the negation governs the request's verb across a parenthetical —
    commas do not end its reach — so the user's prohibition is honoured."""
    assert select("Please do not, under any circumstances, answer in English.") == (
        Selection(ENGLISH, "turn")
    )


def test_a_rhetorical_why_not_is_not_a_negation() -> None:
    """#931 review F6: "Why not respond in Chinese?" suggests Chinese; a bare "not" is not
    a negation token, so the request stands."""
    assert select("Why not respond in Chinese?") == Selection(HANS, "explicit")


def test_a_negation_far_above_the_request_does_not_govern_it() -> None:
    """#931 review F6: a governing negation sits within three words of the request's verb;
    one further up the sentence belongs to another verb, and the request stands."""
    assert select("Don't you think it would be nicer to write your summaries in Chinese?") == (
        Selection(HANS, "explicit")
    )


def test_an_irregularly_spaced_english_name_still_selects() -> None:
    """#931 review F5: a double space or a non-breaking space inside the language name must
    not raise — the name is normalised before the lookup."""
    assert select("Please respond in Simplified  Chinese") == Selection(HANS, "explicit")
    assert select("Reply in Traditional\u00a0Chinese") == Selection(HANT, "explicit")


def test_single_character_negations_inside_words_do_not_negate() -> None:
    """#931 review F2, round 3: 别 as the end of 区别 and 不 as the end of 不得 are parts of
    words, not negations — the request after them stands. 请别 and 决不 are real negations
    still: the request is dropped and the turn's own Chinese wins."""
    assert select("这两者的区别用英文回答") == Selection(ENGLISH, "explicit")
    assert select("我不得不用英文回答") == Selection(ENGLISH, "explicit")
    assert select("请别用英文回答") == Selection(HANS, "turn")
    assert select("决不用英文回答") == Selection(HANS, "turn")


def test_an_english_negation_completed_by_another_verb_does_not_reach_the_request() -> None:
    """#931 review F6, round 3: "I don't know," and "Never mind," complete their own clause
    before the comma — the request that follows is not theirs to void."""
    assert select("I don't know, answer in Chinese") == Selection(HANS, "explicit")
    assert select("Never mind, answer in Chinese") == Selection(HANS, "explicit")


def test_characters_shared_with_simplified_do_not_read_as_traditional() -> None:
    """#931 review F7: 乾 (乾隆), 徵 (宫商角徵羽) and stylistic 於 also occur in Simplified
    text; only unambiguous Traditional forms may pick Traditional."""
    assert select("介绍一下乾隆的历史") == Selection(HANS, "turn")
    assert select("他於是完成了工作") == Selection(HANS, "turn")
    assert select("宫商角徵羽是什么意思") == Selection(HANS, "turn")


def test_more_english_request_shapes_are_honoured() -> None:
    """#931 review F10: the common shapes — another verb, a verb with no "in", a verbless
    fragment, a question — are requests too."""
    assert select("Say it in Chinese.") == Selection(HANS, "explicit")
    assert select("Speak Chinese, please.") == Selection(HANS, "explicit")
    assert select("Chinese, please.") == Selection(HANS, "explicit")
    assert select("Use English for the summary.") == Selection(ENGLISH, "explicit")
    assert select("Can you give the answer in Chinese?") == Selection(HANS, "explicit")


def test_a_statement_about_speaking_a_language_is_not_a_request() -> None:
    """#931 review F10: a declarative sentence about someone (or oneself) speaking a
    language never overrides the turn — only an ask does."""
    assert select("My parents speak in Chinese at home.") == Selection(ENGLISH, "turn")
    assert select("I speak Chinese.") == Selection(ENGLISH, "turn")


def test_verb_first_chinese_requests_are_honoured() -> None:
    """#931 review F11: 请说英文 puts the verb before the name; 请用英文 asks with no verb
    after the name at all."""
    assert select("请说英文") == Selection(ENGLISH, "explicit")
    assert select("请用英文") == Selection(ENGLISH, "explicit")
    assert select("麻烦写中文") == Selection(HANS, "explicit")


def test_a_polite_instruction_to_use_english_for_something_else_is_not_a_request() -> None:
    """#931 review F11's guard: 请用英文 only asks for the reply's language when the name
    ends the ask — 请用英文词典查一下 is about the dictionary, not the reply."""
    assert select("请用英文词典查一下这个词") == Selection(HANS, "turn")


def test_a_chinese_compound_of_name_and_verb_is_not_a_request() -> None:
    """#931 review F12: 写 in 写作, a noun use of 回答, and a statement with a personal
    subject are not asks — and a false match never defeats a real earlier request."""
    assert select("英文写作怎么提高") == Selection(HANS, "turn")
    assert select("他的英文回答很好") == Selection(HANS, "turn")
    assert select("我使用英文回答") == Selection(HANS, "turn")
    assert select("请用中文回答：他的英文回答很好") == Selection(HANS, "explicit")  # noqa: RUF001


def test_a_quoted_request_is_not_the_users_own() -> None:
    """#931 review F13: a language request inside quotes is talked about, not asked for —
    the reply follows the turn's own language."""
    assert select('Please write "in Chinese" on the board.') == Selection(ENGLISH, "turn")
    assert select("他说“请用英文回答”是什么意思？") == Selection(HANS, "turn")  # noqa: RUF001


def test_a_colon_or_semicolon_completes_a_clause_for_the_negation_too() -> None:
    """#931 review F6, round 4: the cue check ends a clause at a colon or semicolon; the
    negation check now does too, so Don't worry no longer voids the request after it."""
    assert select("Don't worry: answer in Chinese") == Selection(HANS, "explicit")
    assert select("Don't worry; answer in Chinese") == Selection(HANS, "explicit")


def test_a_character_shared_by_both_scripts_is_not_traditional_either() -> None:
    """#931 review F7, round 4: 魂 (灵魂, 魂魄) is shared with Simplified — only unambiguous
    forms pick Traditional."""
    assert select("魂魄还在吗") == Selection(HANS, "turn")


def test_more_ask_shapes_are_honoured() -> None:
    """#931 review F10, round 4: a please-led clause holding other work, a first-person
    need, and a translation into a language are asks."""
    assert select("Please summarize this and reply in Chinese") == Selection(HANS, "explicit")
    assert select("Please take a look and answer in Chinese") == Selection(HANS, "explicit")
    assert select("I need the answer in Chinese") == Selection(HANS, "explicit")
    assert select("Translate this into Chinese") == Selection(HANS, "explicit")


def test_a_statement_subject_before_the_name_is_not_an_ask() -> None:
    """#931 review F12, round 5: a mailbox that replies in English and a reported tomorrow are
    statements, not asks — only an empty subject, an addressee (你用英文回答) or a clause that
    itself demands (这个特别要求) still asks."""
    assert select("我的邮箱用英文回复客户") == Selection(HANS, "turn")
    assert select("他说明天用英文回答") == Selection(HANS, "turn")
    assert select("你用英文回答") == Selection(ENGLISH, "explicit")
    assert select("这个特别要求用英文回答") == Selection(ENGLISH, "explicit")


def test_a_quoted_language_name_still_names_the_language() -> None:
    """#931 review F15: when only the name is quoted the ask words around it are the user's
    own — the quotes are emphasis, not a report."""
    assert select("请用“英文”回答") == Selection(ENGLISH, "explicit")
    assert select('Please respond in "Chinese"') == Selection(HANS, "explicit")


def test_a_fully_quoted_turn_still_has_its_own_language() -> None:
    """#931 review F16: a question quoted whole is still the turn's language — quoting it does
    not make it technical text."""
    assert select("“今天天气怎么样？”") == Selection(HANS, "turn")  # noqa: RUF001


def test_a_longer_parenthetical_between_negation_and_request_still_negates() -> None:
    """#931 review F6, round 5: a parenthetical of any length interrupts the negation without
    ending its reach — four words are no different from three."""
    assert select("Please do not, under any circumstances whatsoever, answer in Chinese.") == (
        Selection(ENGLISH, "turn")
    )


def test_an_embedded_question_about_others_is_not_an_ask() -> None:
    """#931 review F10, round 5: a clause whose request verb belongs to my parents, or to the
    user's own practice, talks about others — however politely it opens."""
    assert select("Do you know if my parents speak Chinese?") == Selection(ENGLISH, "turn")
    assert select("Please tell me how you use Chinese at work") == Selection(ENGLISH, "turn")


def test_more_ask_shapes_still_land() -> None:
    """#931 review F10, round 5: ``do it in Chinese`` and an appreciated reply are asks."""
    assert select("Can you do it in Chinese?") == Selection(HANS, "explicit")
    assert select("I'd appreciate it if you could reply in Chinese") == Selection(HANS, "explicit")


def test_common_traditional_surnames_read_as_traditional() -> None:
    """#931 review F14: 張 and 黃 are Traditional-only forms. The shared 廖 stays out: only an
    unambiguous form may pick Traditional (#931 review F7)."""
    assert select("張先生你好") == Selection(HANT, "turn")
    assert select("黃先生你好") == Selection(HANT, "turn")
    assert select("廖先生你好") == Selection(HANS, "turn")


def test_a_first_person_ask_addressed_to_ppma_is_honoured() -> None:
    """#931 review F17: 我希望你 / 我要求你 / 我请你 / 我想让你 — a first-person ask whose
    addressee is PPMA — is an ask, not a statement about the speaker."""
    assert select("我希望你用英文回答") == Selection(ENGLISH, "explicit")
    assert select("我要求你用英文回答") == Selection(ENGLISH, "explicit")
    assert select("我请你用英文回答") == Selection(ENGLISH, "explicit")
    assert select("我想让你用英文回答") == Selection(ENGLISH, "explicit")
    # No addressee: still about the user or someone else, not PPMA.
    assert select("我妈妈请我用英文回答") == Selection(HANS, "turn")


def test_a_bare_name_and_verb_praised_or_compared_is_not_an_ask() -> None:
    """#931 review F12, round 7: 英文回答很好 and its 也-form are statements — an evaluative
    word after the verb makes the pair a topic; 即可 still asks."""
    assert select("这个很好，英文回答也很好") == Selection(HANS, "turn")  # noqa: RUF001
    assert select("英文回答很好") == Selection(HANS, "turn")
    assert select("英文回复即可") == Selection(ENGLISH, "explicit")


def test_an_ever_between_the_negation_and_its_parenthetical_still_negates() -> None:
    """#931 review F6, round 7: an adverb before the parenthetical does not end the negation's
    reach, and ``No English, please`` is no request for English."""
    assert select("Please do not ever, under any circumstances, answer in English") == (
        Selection(ENGLISH, "turn")
    )
    assert select("No English, please.") == Selection(ENGLISH, "turn")


def test_a_first_person_want_names_the_language() -> None:
    """#931 review F10, round 7: ``I want it in Chinese`` and ``English only, please`` are
    asks; an embedded question about Alex is not."""
    assert select("I want it in Chinese") == Selection(HANS, "explicit")
    assert select("English only, please.") == Selection(ENGLISH, "explicit")
    assert select("Do you know if Alex can speak Chinese?") == Selection(ENGLISH, "turn")


def test_more_traditional_surnames_read_as_traditional() -> None:
    """#931 review F14, round 7: 楊, 湯, 莊, 魯, 喬, 畢 are Traditional-only forms."""
    assert select("楊先生你好") == Selection(HANT, "turn")
    assert select("湯先生你好") == Selection(HANT, "turn")
    assert select("莊先生你好") == Selection(HANT, "turn")


def test_the_inherited_script_comes_from_the_prose_not_the_code() -> None:
    """#931 review F18: a scriptless Chinese ask inherits the script of the turn's own prose —
    a Traditional-only character inside a code span (or a URL, or a quoted example) does not
    flip it, and Traditional prose with a Simplified code span stays Traditional."""
    assert select("请用中文介绍 `這個` 的用法") == Selection(HANS, "explicit")
    assert select("請用中文介紹 `这个` 的用法") == Selection(HANT, "explicit")


def test_more_chinese_negations_drop_the_request() -> None:
    """#931 review F19: 不需要, 无需, 不必, 没必要 negate the request that follows them."""
    assert select("不需要用英文回答") == Selection(HANS, "turn")
    assert select("无需用英文回答") == Selection(HANS, "turn")
    assert select("不必用英文回答") == Selection(HANS, "turn")
    assert select("没必要用英文回答") == Selection(HANS, "turn")


def test_a_negated_first_person_wish_is_not_a_request_for_the_refused_language() -> None:
    """#931 review F20: 我不希望你 / 我不需要你 / 我不想让你 / 我不建议你 refuse the
    language — the negation sits before the wish verb, where the addressee before 用 no
    longer hides it, and the wish verb's own negation drops the ask."""
    assert select("我不希望你用英文回答") == Selection(HANS, "turn")
    assert select("我不需要你用英文回答") == Selection(HANS, "turn")
    assert select("我不想让你用英文回答") == Selection(HANS, "turn")
    assert select("我不建议你用英文回答") == Selection(HANS, "turn")


def test_a_first_person_ask_for_help_is_honoured() -> None:
    """#931 review F17, round 8: 我希望你帮我 / 我想你帮我 — the addressee followed by a
    help phrase still addresses PPMA, not the speaker."""
    assert select("我希望你帮我用英文回答") == Selection(ENGLISH, "explicit")
    assert select("我想你帮我用英文回答") == Selection(ENGLISH, "explicit")


def test_a_bare_name_and_verb_contrasted_with_another_is_not_an_ask() -> None:
    """#931 review F12, round 8: 英文回答和中文回答有什么区别 asks about the two answers —
    a contrast straight after the verb makes the pair a topic, not an ask."""
    assert select("英文回答和中文回答有什么区别") == Selection(HANS, "turn")
    assert select("英文回答还是中文回答？") == Selection(HANS, "turn")  # noqa: RUF001


def test_a_negation_before_an_owning_verb_does_not_reach_the_request() -> None:
    """#931 review F6, round 8: Don't forget to reply in Chinese asks for Chinese — the
    negation is forget's, and the request rides on it."""
    assert select("Don't forget to reply in Chinese") == Selection(HANS, "explicit")


def test_a_gerund_request_and_a_leading_please_are_asks() -> None:
    """#931 review F10, round 8: Would you mind replying in Chinese? and Please, in English.
    are requests too — a gerund builds on the request verbs, and a please before the name
    asks as much as one after it."""
    assert select("Would you mind replying in Chinese?") == Selection(HANS, "explicit")
    assert select("Please, in English.") == Selection(ENGLISH, "explicit")
    # A gerund opening its own clause is a phrase about the language, not an imperative.
    assert select("Speaking Chinese is hard for me") == Selection(ENGLISH, "turn")


def test_a_wish_about_content_being_in_a_language_is_not_a_request() -> None:
    """#931 review F21: I want to know if the email is in Chinese asks about the email —
    the wish's object is the content, not the reply."""
    assert select("I want to know if the email is in Chinese") == Selection(ENGLISH, "turn")
    assert select("I need to check whether the UI is in Chinese") == Selection(ENGLISH, "turn")
    assert select("I want it in Chinese") == Selection(HANS, "explicit")


def test_a_bare_chinese_ask_with_a_final_particle_still_asks() -> None:
    """#931 review F22: 请用英文吧 and 请用英文啊 — a sentence-final particle after the name
    does not end the ask."""
    assert select("请用英文吧") == Selection(ENGLISH, "explicit")
    assert select("请用英文啊") == Selection(ENGLISH, "explicit")


def test_a_discourse_lead_in_before_a_please_fragment_does_not_negate_it() -> None:
    """#931 review F6, round 9: Never mind, in Chinese please. still asks — the lead-in
    completes its own clause before the comma that opens the request's."""
    assert select("Never mind, in Chinese please.") == Selection(HANS, "explicit")
    assert select("Don't worry, Chinese please.") == Selection(HANS, "explicit")


def test_a_first_person_wish_to_act_is_not_an_ask_but_an_adverb_does_not_hide_it() -> None:
    """#931 review F10, round 9: I want to use Chinese more is the speaker's own goal, not
    an ask of PPMA, while I really want it in Chinese is the wish it always was."""
    assert select("I want to use Chinese more") == Selection(ENGLISH, "turn")
    assert select("I really want it in Chinese") == Selection(HANS, "explicit")


def test_a_bare_name_and_verb_before_a_question_or_a_wider_connector_is_not_an_ask() -> None:
    """#931 review F12, round 9: 英文回答可以吗 and 英文回答以及中文回答有什么区别 ask
    about the phrase — 可以 and 以及 make it a topic, like 和 before them."""
    assert select("英文回答可以吗？") == Selection(HANS, "turn")  # noqa: RUF001
    assert select("英文回答以及中文回答有什么区别") == Selection(HANS, "turn")


def test_a_first_person_ask_with_a_filler_after_the_addressee_is_honoured() -> None:
    """#931 review F17, round 9: 我希望你能 / 我希望你直接 / 我想要你 — an auxiliary, an
    adverb or the compound 想要 between the wish verb and the addressee still asks PPMA."""
    assert select("我希望你能用英文回答") == Selection(ENGLISH, "explicit")
    assert select("我希望你直接用英文回答") == Selection(ENGLISH, "explicit")
    assert select("我想要你用英文回答") == Selection(ENGLISH, "explicit")


def test_a_negation_far_before_the_wish_verb_still_refuses() -> None:
    """#931 review F20, round 9: 我并没有想让你 / 我从未想让你 — an emphatic 有 on the
    negation or a never before the wish verb refuses all the same."""
    assert select("我并没有想让你用英文回答") == Selection(HANS, "turn")
    assert select("我从未想让你用英文回答") == Selection(HANS, "turn")


def test_a_wish_to_confirm_content_is_not_a_request_either() -> None:
    """#931 review F21, round 9: I want to confirm the email is in Chinese asks about the
    email — a copula closing the gap states the content's language, like an if-clause."""
    assert select("I want to confirm the email is in Chinese") == Selection(ENGLISH, "turn")


def test_a_wish_for_the_reply_survives_an_if_parenthetical_or_a_content_object() -> None:
    """#931 review F23: I'd like, if possible, the answer in Chinese. asks — an if inside
    a parenthetical, or see/know as the wish's own object, does not make it about content."""
    assert select("I'd like, if possible, the answer in Chinese.") == Selection(HANS, "explicit")
    assert select("I want to see the summary in Chinese.") == Selection(HANS, "explicit")
    assert select("I want to know your view, in Chinese.") == Selection(HANS, "explicit")


def test_negation_tokens_inside_unrelated_words_do_not_void_a_request() -> None:
    """#931 review F2: 别 inside 特别, a 不用 about something else, an English "not" in an
    earlier clause — none of them touch the request that follows. A Chinese negation must
    stand directly before the request, and the English one must share its clause."""
    assert select("特别是这个，请用英文回答") == Selection(ENGLISH, "explicit")  # noqa: RUF001
    assert select("不用总结，请用英文回答") == Selection(ENGLISH, "explicit")  # noqa: RUF001
    assert select("This is not urgent, please respond in Chinese") == Selection(HANS, "explicit")
    # 别 further up the same clause (特别要求 in between) is not the request's negation.
    assert select("这个特别要求用英文回答") == Selection(ENGLISH, "explicit")


def test_a_mixed_turn_uses_the_dominant_language() -> None:
    # Han characters carry the sentence; the embedded technical English does not flip it.
    assert select("帮我看看 GitHub PR #123 的 CI failure。") == Selection(HANS, "turn")
    # An English sentence with one quoted Chinese word stays English.
    assert select("I finished the report, except the 总结 part") == Selection(ENGLISH, "turn")


def test_a_traditional_mixed_turn_stays_traditional() -> None:
    assert select("這個 issue 我幫你修好了") == Selection(HANT, "turn")


def test_technical_text_alone_shows_no_clear_language() -> None:
    assert select("https://github.com/Jianyu010/PPMA/pull/983") == Selection(ENGLISH, "default")
    assert select("`git rebase --onto main`") == Selection(ENGLISH, "default")
    assert select("123") == Selection(ENGLISH, "default")
    assert select("。。。") == Selection(ENGLISH, "default")


def test_a_one_word_latin_turn_is_still_ambiguous() -> None:
    assert select("OK") == Selection(ENGLISH, "default")
    assert select("yes please") == Selection(ENGLISH, "turn")


def test_an_ambiguous_turn_falls_back_to_the_most_recent_clear_turn() -> None:
    assert select("OK", recent=["你好，帮我总结一下今天的待办事项。"]) == (  # noqa: RUF001
        Selection(HANS, "recent")
    )
    # The newest clear turn wins, not the oldest.
    assert select("OK", recent=["你好，帮我总结一下。", "What do I need to do tomorrow?"]) == (  # noqa: RUF001
        Selection(ENGLISH, "recent")
    )


def test_an_ambiguous_turn_skips_unclear_earlier_turns() -> None:
    assert select("OK", recent=["123", "https://example.com", "請幫我整理明天的行程。"]) == (
        Selection(HANT, "recent")
    )


def test_a_clear_turn_ignores_the_recent_history() -> None:
    assert select("What do I need to do tomorrow?", recent=["你好"]) == Selection(ENGLISH, "turn")


def test_the_earlier_turns_are_needed_only_when_the_turn_shows_no_language() -> None:
    """#931 review F3: the caller reads the space's ledger only when the fallback can decide
    the reply's language — a turn with its own language, or an explicit request, never does."""
    assert needs_recent("OK")
    assert not needs_recent("我平时运动多吗？")  # noqa: RUF001
    assert not needs_recent("What about my sleep?")
    assert not needs_recent("请用英文回答：我今天有哪些任务？")  # noqa: RUF001


def test_an_explicit_earlier_turn_is_a_valid_fallback() -> None:
    assert select("OK", recent=["请用英文回答：我今天有哪些任务？"]) == (  # noqa: RUF001
        Selection(ENGLISH, "recent")
    )


def test_the_instruction_names_the_language_and_the_boundaries() -> None:
    told = instruction(Selection(HANS, "turn"))
    assert "Simplified Chinese" in told
    # Robust to English context: the rest of the request never changes the reply's language.
    assert "whatever language the rest of this request" in told
    # The boundary rule: identifiers, code and quoted text are never translated.
    assert "identifiers" in told
    assert "never translate them" in told


def test_the_instruction_says_why_for_each_reason() -> None:
    assert "asked you to answer" in instruction(Selection(ENGLISH, "explicit"))
    assert "The user's turn is written in" in instruction(Selection(HANT, "turn"))
    assert "earlier turns" in instruction(Selection(HANT, "recent"))
    told = instruction(Selection(ENGLISH, "default"))
    assert "shows no clear language" in told
    assert "English" in told


def test_the_command_instruction_names_the_user_read_texts_and_the_boundaries() -> None:
    """#1024: the Commander writes the ``ui.*`` texts in the conversation's language — asks'
    options too — and never translates what is not text the user reads. A ``ui.notify``'s body
    *is* a command argument and is translated, so the boundary cannot name the command
    arguments (#1024 review F2)."""
    told = copy_instruction(Selection(HANS, "turn"))
    assert "Simplified Chinese" in told
    for text in ("`ui.notify`", "`ui.ask`", "options", "body", "resource titles"):
        assert text in told
    assert "whatever language the rest of this request" in told
    assert "not text the user reads" in told
    assert "JSON property names" in told
    assert "never translate it" in told
    assert "command arguments" not in told


def test_the_command_instruction_says_why_for_each_reason() -> None:
    assert "asked you to answer" in copy_instruction(Selection(ENGLISH, "explicit"))
    assert "The user's turn is written in" in copy_instruction(Selection(HANT, "turn"))
    assert "earlier turns" in copy_instruction(Selection(HANT, "recent"))
