"""#773 A05: the record of a routed ask is counts, never the words that were routed.

Two things outlive the reply the owner is waiting for: the routing trace the settings UI reads
(§16) and the shadow pair held for a comparison that does not exist yet (§18). Both are honest
about almost everything except what was asked, and that exception is the whole point of this file
— a diagnostics page that quoted the question, a log line that carried a provider's error text, or
a status model with a field for the last prompt would each turn "what did routing do" into a second
copy of the owner's private traffic.

The three cases here hold the three surfaces to the same rule. The counts and the log carry numbers,
ids and task names (H08); a broken engine is named by its error type and never quoted; the status
models have no field a prompt or an answer could be put into, so the next person who wants one has
to make that a decision rather than a side effect. The pair itself still holds the question and both
answers — that is what a pair is for — so the third case checks that the content is really there, in
memory, and that the numbers beside it are not.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import get_args

import pytest
from pydantic import BaseModel, ValidationError

from ppma.hyper_agent.adapters.agents.local_router import LocalRouterAgent
from ppma.hyper_agent.adapters.agents.switch_stats import SwitchStats
from ppma.hyper_agent.ports.ask import (
    Agent,
    AskAnswer,
    AskBudget,
    AskRequest,
    TextShape,
)
from ppma.hyper_agent.ports.errors import TransientInferenceError
from ppma.hyper_agent.ports.settings import (
    LocalEngineView,
    RoutingCounts,
    RoutingSettings,
    RoutingView,
    ShadowCoverage,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage

NOW = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)

# One marker for every word that must not travel: the question, both answers, and the text of the
# error a broken engine raises. A single needle keeps the scan honest — any of them appearing
# anywhere in a report is the failure this file is about.
MARKER = "CANARY-773"
QUESTION = f"{MARKER} what did I spend on the dentist?"
API_TEXT = f"{MARKER} the API's answer"
LOCAL_TEXT = f"{MARKER} the local answer"
BROKEN = f"{MARKER} connect to the engine failed"


class Answering:
    """A leg that answers with a fixed text, and records every request it was asked."""

    def __init__(self, label: str, text: str, *, error: BaseException | None = None) -> None:
        self.label = label
        self.text = text
        self.error = error
        self.request_id: str | None = "req-canary"
        self.seen: list[AskRequest] = []

    @property
    def name(self) -> str:
        return self.label

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        if self.error is not None:
            raise self.error
        return AskAnswer(
            text=self.text,
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(
                adapter=self.label, model=self.label, at=NOW, request_id=self.request_id
            ),
            usage=Usage(input_tokens=1, output_tokens=1),
        )


def _view(*, enabled: bool = True) -> RoutingView:
    return RoutingView(
        settings=RoutingSettings(
            enabled=True,
            max_target_switches=1,
            interactive_deadline_seconds=30.0,
        ),
        local=LocalEngineView(
            deployment_mode="external",
            base_url="http://127.0.0.1:11434/v1",
            model="qwen3:4b",
        ),
        api_ready=True,
    )


def _ask() -> AskRequest:
    return AskRequest(
        task="converse.reply",
        instructions="reply",
        question=QUESTION,
        shape=TextShape(),
        budget=AskBudget(max_seconds=30),
    )


def _router(
    api: Agent,
    local: Agent,
    view: RoutingView,
    *,
    stats: SwitchStats | None = None,
) -> LocalRouterAgent:
    return LocalRouterAgent(
        api,
        lambda: local,
        state=lambda: view,
        clock=lambda: NOW,
        stats=stats,
    )


def _models_in(annotation: object) -> list[type[BaseModel]]:
    """The Pydantic models an annotation can be: itself, or what its arguments can be."""
    found: list[type[BaseModel]] = []
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        found.append(annotation)
    for argument in get_args(annotation):
        found.extend(_models_in(argument))
    return found


def _field_names(model: type[BaseModel], seen: set[type[BaseModel]] | None = None) -> list[str]:
    """Every field name reachable from ``model``, including the ones nested models carry."""
    seen = set() if seen is None else seen
    if model in seen:
        return []
    seen.add(model)
    names: list[str] = []
    for name, field in model.model_fields.items():
        names.append(name)
        for nested in _models_in(field.annotation):
            names.extend(_field_names(nested, seen))
    return names


def _strings(value: object) -> list[str]:
    """Every string inside a JSON-shaped value, keys included.

    A leak does not have to be a value: a status payload could put the question in a dict key just
    as easily, which is why the scan walks keys as well.
    """
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [str(key) for key in value] + [
            text for item in value.values() for text in _strings(item)
        ]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _strings(item)]
    return []


def _leaks(value: object) -> list[str]:
    """The strings in ``value`` that carry the marker, i.e. what must never have been reported."""
    return [text for text in _strings(value) if MARKER in text]


# --- the counts and the log -----------------------------------------------------------------


def test_the_routing_numbers_and_the_log_never_carry_the_question(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A05: the trace says which engine was tried and which one answered. It never says what was
    # asked, and neither does the log the same ask writes — the task name is the whole of what a
    # reader gets (H08). Both states of the switch are covered, because "no local answer" is not the
    # only thing that must stay out of the report: a switch writes its own line, and that line is
    # the one this file's canary would land in. The comparison's own report is pinned by field list
    # below rather than sampled here: with no comparison in either state (§8.3.4) a live one would
    # have nothing to report, and a report of zeros proves nothing about a report of content.
    async def scenario() -> tuple[RoutingCounts, RoutingCounts]:
        # The same words in both states, and the canary in each of them: local answers, then local
        # fails so the API answers and the switch is logged.
        answered_stats = SwitchStats(clock=lambda: NOW)
        answered = _router(
            Answering("api", API_TEXT),
            Answering("local", LOCAL_TEXT),
            _view(),
            stats=answered_stats,
        )
        local_answer = await answered.ask(_ask())
        assert local_answer.text == LOCAL_TEXT, "the local engine is the first target"

        switched_stats = SwitchStats(clock=lambda: NOW)
        switched = _router(
            Answering("api", API_TEXT),
            Answering("local", LOCAL_TEXT, error=TransientInferenceError(BROKEN)),
            _view(),
            stats=switched_stats,
        )
        api_answer = await switched.ask(_ask())
        assert api_answer.text == API_TEXT, "the API answers after the local leg fails"
        return answered_stats.snapshot(), switched_stats.snapshot()

    with caplog.at_level(logging.DEBUG, logger="ppma"):
        local_counts, switched_counts = asyncio.run(scenario())

    # Non-vacuous: both asks happened and were counted, so the absence of the marker below is the
    # surface being silent rather than nothing having been reported.
    assert (local_counts.asks, local_counts.answered_local) == (1, 1)
    assert (switched_counts.asks, switched_counts.answered_api, switched_counts.switched) == (
        1,
        1,
        1,
    )
    assert _leaks(local_counts.model_dump(mode="json")) == []
    assert _leaks(switched_counts.model_dump(mode="json")) == []
    assert caplog.records, "the switching ask is expected to leave a trace to inspect"
    messages = [record.getMessage() for record in caplog.records]
    assert any("converse.reply" in message for message in messages), messages
    assert not [message for message in messages if MARKER in message], (
        "a log line quoted the question or an answer"
    )


def test_a_broken_engine_is_named_and_never_quoted(caplog: pytest.LogCaptureFixture) -> None:
    # A05, H05: an error's text is the provider's, and a provider that quotes the prompt back at
    # the caller would put it in the status and in the log. Both surfaces use the error's type
    # name, so "why did it fail" is answered without "what was it asked".
    async def scenario() -> RoutingCounts:
        api = Answering("api", API_TEXT)
        local = Answering("local", LOCAL_TEXT, error=TransientInferenceError(BROKEN))
        stats = SwitchStats(clock=lambda: NOW)
        router = _router(api, local, _view(enabled=True), stats=stats)
        with caplog.at_level(logging.DEBUG, logger="ppma"):
            answer = await router.ask(_ask())
        assert answer.text == API_TEXT, "the API answers after the local leg fails"
        return stats.snapshot()

    counts = asyncio.run(scenario())

    # The failure is reported by name, in both places, and the names are what is counted.
    assert counts.reasons == {"error": 1}
    assert counts.switched == 1
    assert counts.answered_api == 1
    assert _leaks(counts.model_dump(mode="json")) == []
    messages = [captured.getMessage() for captured in caplog.records]
    assert any("TransientInferenceError" in message for message in messages), messages
    assert not [message for message in messages if MARKER in message], (
        "a log line quoted the failing engine's error text"
    )


# --- the shape of the report ----------------------------------------------------------------


def test_the_status_models_have_nowhere_to_put_a_prompt() -> None:
    # A05: the fields are the decision. Adding one is how content would arrive, so the list is
    # pinned and a new field has to be argued for rather than slipped in beside the counts.
    assert set(RoutingCounts.model_fields) == {
        "asks",
        "first_api",
        "first_local",
        "answered_api",
        "answered_local",
        "switched",
        # One integer: how many asks a step-2 filter kept from the local model at all. A count, so
        # it says nothing about what was asked (§16, §20 R13).
        "not_asked",
        "failed",
        "reasons",
        "last_reason",
        "last_at",
        # One duration: how long the last routed ask took, in whole milliseconds (§16). A number
        # about this process's own waiting, so it names nothing that was asked.
        "last_latency_ms",
        "shadow",
    }
    assert set(ShadowCoverage.model_fields) == {
        "stored",
        "held",
        "settled",
        "answered",
        "failed",
        "pending",
        "duplicates",
        "busy_skips",
        "dropped",
        "closed_skips",
        "skips",
        # What the comparisons cost the machine, and how many runs reported it: numbers about this
        # computer, never about what was asked (B07, B08).
        "local_input_tokens",
        "local_output_tokens",
        "costed",
        "uncosted",
        # What the comparison said, and why it could not say more: three verdicts and one reason
        # count. Still nothing that names a request, a label or an answer (H08, §18.5).
        "equivalent",
        "differs",
        "uncomparable",
        "verdict_reasons",
        # Which model each settled pair is evidence about, keyed by the short engine spelling. A
        # model name is not a prompt and not an answer: the routing view already reports the bound
        # one, so a count beside it adds no disclosure - and without it a sample collected from a
        # model the owner has since swapped would be read as evidence about the new one (H10, E04).
        "by_local_model",
        # How many settled pairs came from each space (§20 A06). A space is a place the owner's
        # turn happened in, whose name the GUI already shows in its own switcher — not a request, a
        # question, a label or an answer. It is here because §18.3 forbids mixing the private
        # samples of different spaces, and a count that cannot be read per space would hide that
        # mixture inside a total rather than disclose anything.
        "by_space",
        # The part of that spend a reply used, so a promoted shadow is charged once and not twice
        # (line 452). Counts and token counts only: no field here names the request it answered.
        "promoted",
        "promoted_input_tokens",
        "promoted_output_tokens",
        # One evidence profile per engine: the same identity key as ``by_local_model`` and six
        # counts plus their derived share. Nothing here is an answer, a question or a request id,
        # and the profile is rebuilt from the records on every read rather than stored (§18.3).
        "profiles",
    }
    for model in (RoutingCounts, ShadowCoverage):
        assert model.model_config.get("extra") == "forbid"
    # And an unknown field is refused rather than carried along with the counts, so a caller
    # cannot attach the question to the report it hands to the UI.
    with pytest.raises(ValidationError):
        RoutingCounts(**{"asks": 1, "last_prompt": QUESTION})


def test_the_settings_view_has_nowhere_to_put_a_key() -> None:
    # A05: the local settings payload is what the browser reads back, so a credential field would
    # be a key on its way to a page. No field anywhere the view can reach names one, and none names
    # the words a prompt would arrive in. A count of context tokens is not one of these: it is a
    # size, not a secret.
    forbidden = (
        "key",
        "secret",
        "password",
        "credential",
        "prompt",
        "question",
        "answer",
        "completion",
        "transcript",
    )
    names = _field_names(RoutingView) + _field_names(LocalEngineView)
    assert names, "the walk found no fields, so it proves nothing"
    offenders = [name for name in names if any(word in name.lower() for word in forbidden)]
    assert offenders == [], (
        f"the settings view reads back a field that is not safe to show: {offenders}"
    )
