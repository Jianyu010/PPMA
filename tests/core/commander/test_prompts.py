"""``prompts``: the Commander's framings are the prompts doc's text, verbatim."""

from pathlib import Path

from ppma.core.commander import prompts

DOC = Path(__file__).parents[3] / "docs" / "specs" / "epistemic-core-v0-prompts.md"


def _quoted(doc: str) -> str:
    """The doc's blockquote lines, unquoted, one text."""
    lines = [line for line in doc.splitlines() if line.startswith(">")]
    return "\n".join(line[2:] if line.startswith("> ") else line[1:] for line in lines)


def test_the_decide_framing_is_the_prompts_doc_verbatim() -> None:
    assert prompts.DECIDE_FRAMING.strip() in _quoted(DOC.read_text(encoding="utf-8"))


def test_the_decide_framing_says_where_ui_commands_go() -> None:
    # #428: one answer sent its ask to app "ui.ask". `target` is an app id, never a command.
    framing = prompts.DECIDE_FRAMING
    assert "never a command name" in framing
    assert "the app the event came in" in framing
    # #609: a matter of several apps, or one `came_in` cannot show, goes to PPMA's own app
    assert "`inbox`, PPMA's own app" in framing
    assert "`connected: false`" in framing
    # #738: an app that lists `ui_commands` takes only those
    assert "not in its `ui_commands`" in " ".join(framing.split())


def test_the_decide_framing_keeps_answered_and_silent_asks_closed() -> None:
    # #690: an answer that put the matter off, then silence, and the same question came back
    framing = prompts.DECIDE_FRAMING
    assert "`ASKED`" in framing
    assert "silence is an answer" in framing
    assert "don't worry about it" in framing


def test_the_decide_framing_offers_past_answers_as_choices() -> None:
    # #1045: the owner kept answering "me" into an empty text box
    framing = " ".join(prompts.DECIDE_FRAMING.split())
    assert "offer their past answers as `options`" in framing
    assert "keeping `allow_free_text` true" in framing
    assert "Drop the answers that no longer fit" in framing


def test_actionable_work_requests_move_items_forward() -> None:
    # #685: reporting actionable items should also advance work that can safely proceed.
    framing = prompts.DECIDE_FRAMING
    assert "user explicitly asks which work is actionable" in framing
    assert "safe next step for every actionable item" in framing
    assert "instead of listing it" in framing
    assert "missing user" in framing


def test_capability_gaps_are_explained_before_preferences_are_requested() -> None:
    framing = " ".join(prompts.DECIDE_FRAMING.split())
    assert "Diagnose capability gaps before asking for preferences" in framing
    assert "missing data source or integration" in framing
    assert "only when that answer would let you act with the tools available" in framing
    assert (
        "do not imply that collecting preferences alone will make the request executable" in framing
    )


def test_the_decide_framing_spends_no_command_on_a_bare_acknowledgement() -> None:
    # #695: the feed shows a request at once; a "received" notice from the model is minutes late.
    assert "never send a command only to say so" in " ".join(prompts.DECIDE_FRAMING.split())


def test_the_decide_framing_answers_a_request_with_the_action_or_an_ask() -> None:
    # #1008: a request got the model's reasoning back as a notice, with no action and no ask.
    framing = " ".join(prompts.DECIDE_FRAMING.split())
    assert "A `user_request` in `WOKE_BY` is answered in this decision" in framing
    assert "do what it asks, or `ui.ask` for the one input only the user can give" in framing
    assert "`review` is PPMA's own record of why; the user never reads it" in framing


def test_the_decide_framing_asks_only_what_ppma_can_act_on() -> None:
    # #1046: an ask whose answer no tool or dispatch can act on is not asked at all.
    framing = " ".join(prompts.DECIDE_FRAMING.split())
    assert "name to yourself the tool in `TOOLS` or the dispatch that will act on the" in framing
    assert "or the surface, `ASKED` or `RECENT_FAILURES` shows PPMA cannot do it" in framing
    assert "stay silent, or notify once if the user should know" in framing
    assert "Never ask the user to supply material PPMA could not use" in framing


def test_the_decide_framing_writes_user_text_in_plain_words() -> None:
    # #1048: a question window said "the v0 memory model review on PPMA issue #350", internal
    # wording and a bare number the owner did not know.
    framing = " ".join(prompts.DECIDE_FRAMING.split())
    assert "Write what the user reads (every `ui.ask` and `ui.notify` text) in plain words" in (
        framing
    )
    assert "no internal code names, ids, entry wording or project jargon" in framing
    assert "say what it is (its repository and title), never just a number or a nickname" in (
        framing
    )


def test_the_decide_framing_offers_a_doctor_and_never_diagnoses() -> None:
    # #1033: health copy the user reads suggests a doctor and names no condition.
    framing = " ".join(prompts.DECIDE_FRAMING.split())
    assert "(`ui.ask`, `ui.notify`, `ui.deliver_brief`) touches their health" in framing
    assert "suggest they talk to a doctor about it" in framing
    assert 'Never diagnose: name no condition or disease, and never write "diagnose"' in framing
