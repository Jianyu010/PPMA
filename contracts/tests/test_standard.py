"""Tests for reserved-type payloads and the standard-type registry (docs/contract.md §4)."""

import re
from collections.abc import Callable

import pytest
from pydantic import ValidationError

from ppma_contracts.base import MESSAGE_TYPE_PATTERN, RESERVED_NAMESPACES
from ppma_contracts.envelope import Message
from ppma_contracts.standard import (
    COMMAND_OUTCOME,
    RESOURCES_READ,
    STANDARD_TYPES,
    CommandOutcomePayload,
    Direction,
    OutcomeStatus,
    ResourcesReadResult,
    UiAskArgs,
    UiAskResult,
    UiNotifyArgs,
    parse_payload,
)

RESERVED_WITH_STANDARD_TYPES = {
    "app",
    "command",
    "user",
    "policy",
    "import",
    "ppma",
    "ui",
    "resources",
}


def test_standard_type_names_are_valid_and_reserved() -> None:
    for name in STANDARD_TYPES:
        assert re.fullmatch(MESSAGE_TYPE_PATTERN, name) is not None
        assert name.split(".")[0] in RESERVED_NAMESPACES


def test_every_reserved_namespace_with_standard_types_is_covered() -> None:
    namespaces = {name.split(".")[0] for name in STANDARD_TYPES}
    assert namespaces == RESERVED_WITH_STANDARD_TYPES
    assert namespaces <= set(RESERVED_NAMESPACES)


def test_all_seventeen_standard_types_are_registered() -> None:
    assert len(STANDARD_TYPES) == 17


def test_command_outcome_modified_requires_modified_args() -> None:
    with pytest.raises(ValidationError):
        CommandOutcomePayload(status="modified", path="auto")


def test_command_outcome_modified_with_args_is_valid() -> None:
    payload = CommandOutcomePayload(
        status="modified", path="asked", modified_args={"start": "09:00"}
    )
    assert payload.status is OutcomeStatus.MODIFIED


def test_command_outcome_dismissed_requires_asked_path() -> None:
    assert CommandOutcomePayload(status="dismissed", path="asked").status is OutcomeStatus.DISMISSED
    with pytest.raises(ValidationError, match="path 'asked'"):
        CommandOutcomePayload(status="dismissed", path="auto")


def test_command_outcome_other_status_forbids_modified_args() -> None:
    with pytest.raises(ValidationError):
        CommandOutcomePayload(status="executed", path="auto", modified_args={"start": "09:00"})


def test_command_outcome_round_trips() -> None:
    payload = CommandOutcomePayload(status="executed", path="auto", result="ok")
    assert CommandOutcomePayload.model_validate_json(payload.model_dump_json()) == payload


def test_ui_ask_free_text_required_when_no_options() -> None:
    with pytest.raises(ValidationError):
        UiAskArgs(question="q?", allow_free_text=False)


def test_ui_ask_with_options_may_disallow_free_text() -> None:
    args = UiAskArgs(question="q?", options=["a", "b"], allow_free_text=False)
    assert args.options == ["a", "b"]


def test_ui_ask_result_option_index_non_negative() -> None:
    with pytest.raises(ValidationError):
        UiAskResult(answer="a", option_index=-1)


def test_resources_read_result_requires_exactly_one_of_text_or_url() -> None:
    with pytest.raises(ValidationError):
        ResourcesReadResult()
    with pytest.raises(ValidationError):
        ResourcesReadResult(text="inline", url="https://example.com/x")
    assert ResourcesReadResult(text="inline").text == "inline"
    assert ResourcesReadResult(url="https://example.com/x").url == "https://example.com/x"


def test_ui_notify_severity_defaults_to_info() -> None:
    args = UiNotifyArgs(title="t", body="b")
    assert args.severity == "info"


def test_ui_notify_accepts_each_severity() -> None:
    assert UiNotifyArgs(title="t", body="b", severity="info").severity == "info"
    assert UiNotifyArgs(title="t", body="b", severity="warning").severity == "warning"
    assert UiNotifyArgs(title="t", body="b", severity="critical").severity == "critical"


def test_ui_notify_rejects_unknown_severity() -> None:
    with pytest.raises(ValidationError):
        UiNotifyArgs(title="t", body="b", severity="urgent")


def test_ui_notify_payload_without_severity_still_parses(
    make_message: Callable[..., Message],
) -> None:
    message = make_message(
        kind="command",
        type="ui.notify",
        target="notes",
        confidence=0.9,
        rationale="r",
        decision_id="01J9Q0GRYV4F8E6PXZB6H0X9M0",
        expires_at="2026-10-10T00:00:00Z",
        payload={"title": "t", "body": "b"},
    )
    parsed = parse_payload(message)
    assert isinstance(parsed, UiNotifyArgs)
    assert parsed.severity == "info"


def test_parse_payload_returns_none_for_unknown_type(make_message: Callable[..., Message]) -> None:
    message = make_message(type="notes.page_saved", payload={"whatever": 1})
    assert parse_payload(message) is None


def test_parse_payload_returns_typed_model_for_command_outcome(
    make_message: Callable[..., Message],
) -> None:
    message = make_message(type=COMMAND_OUTCOME, payload={"status": "executed", "path": "auto"})
    parsed = parse_payload(message)
    assert isinstance(parsed, CommandOutcomePayload)
    assert parsed.status is OutcomeStatus.EXECUTED


def test_parse_payload_raises_validation_error_for_bad_payload(
    make_message: Callable[..., Message],
) -> None:
    message = make_message(type=COMMAND_OUTCOME, payload={"status": "bogus", "path": "auto"})
    with pytest.raises(ValidationError):
        parse_payload(message)


def test_parse_payload_raises_on_kind_mismatch(make_message: Callable[..., Message]) -> None:
    message = make_message(
        kind="command",
        type=COMMAND_OUTCOME,
        target="notes",
        confidence=0.9,
        rationale="r",
        decision_id="01J9Q0GRYV4F8E6PXZB6H0X9M0",
        expires_at="2026-10-10T00:00:00Z",
        payload={"status": "executed", "path": "auto"},
    )
    with pytest.raises(ValueError, match="is a event type"):
        parse_payload(message)


def test_resources_read_is_a_command_with_a_result_model() -> None:
    entry = STANDARD_TYPES[RESOURCES_READ]
    assert entry.kind.value == "command"
    assert entry.direction is Direction.PPMA_TO_APP
    assert entry.result_model is ResourcesReadResult
