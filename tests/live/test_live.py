"""Live-model tests: synthetic app events through a real inference backend (spec §17, gate 2).

Run nightly on hp-laptop after the soak (``nightly.yml`` ``live``, ADR-0021 Amendment 4, #527)
or by hand, never in PR CI: ``make live`` (``uv run pytest -m live tests/live -s``).
``PPMA_LIVE_AGENT`` picks the agent: ``claude-code`` (default; the development machine's
``claude`` CLI, ``PPMA_AGENT_MODEL`` picks the model, default ``claude-sonnet-5-5``) or
``openai`` (an OpenAI-compatible gateway: ``PPMA_LLM_BASE_URL``, ``PPMA_LLM_MODEL``,
``PPMA_LLM_API_KEY``, as for ``ppma serve --agent openai``). The agent sits behind the same call
policy as a served one, and ``PPMA_LIVE_MAX_CALLS`` caps each test's engine calls (every attempt
counted). ``PPMA_AGENT_TIMEOUT`` gives a slow model a longer per-ask wall limit (the same bound
``ppma serve --agent-timeout`` sets, #564); unset, it is 120 s.

The generated meal, user request, reminder and watch records are test fixtures, not events from
an external app. These tests check real model inference through the PPMA Core, but cannot prove
real connector -> external app effects (#1708). That requires the separate live-app-e2e evidence
lane. Each test prints its calls, tokens and wall time.
"""

import asyncio
import json
import os
import re
import time
import urllib.error
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from ppma.api.local import LOCAL_SPACE
from ppma.bootstrap import LLM_LANE_RETRY, build, build_llm_client
from ppma.bootstrap.wiring import AGENT_HIDDEN_PATHS
from ppma.core.flow.health import names_condition, suggests_doctor
from ppma.hyper_agent.adapters.agents.call_policy import CallPolicy, CallPolicyAgent
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.adapters.agents.tally import CallCap, CappedAgent
from ppma.hyper_agent.ports.ask import DEFAULT_ASK_SECONDS, Agent, AskAnswer, AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.explain import Explanation
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.manifest import AppManifest, ToolDecl
from ppma_contracts.memory import MemoryView
from ppma_contracts.standard import PPMA_MEMORY_UPDATED, UI_ASK, UI_DELIVER_BRIEF, UI_NOTIFY
from tests.api import helpers

pytestmark = pytest.mark.live

AUTH = helpers.AUTH
JSON = helpers.JSON_HEADERS
SPACE = "live"
LIVE_AGENT = os.environ.get("PPMA_LIVE_AGENT", "claude-code")
MODEL = os.environ.get("PPMA_AGENT_MODEL", "claude-sonnet-5-5")
_CAP = os.environ.get("PPMA_LIVE_MAX_CALLS")
MAX_CALLS = int(_CAP) if _CAP else None
_TIMEOUT = os.environ.get("PPMA_AGENT_TIMEOUT")
AGENT_TIMEOUT = float(_TIMEOUT) if _TIMEOUT else None
"""The per-ask wall limit, as ``ppma serve --agent-timeout`` sets it (#564)."""
ASK_LIMIT = AGENT_TIMEOUT if AGENT_TIMEOUT is not None else DEFAULT_ASK_SECONDS
"""One ask's bound: the flag's, else the deployment default (#564)."""
ASK_PATH = 5
"""The asks one trigger runs in sequence: gate, extract, a second extract, jurisdiction, decide."""
WAIT = max(240.0, ASK_PATH * ASK_LIMIT + LLM_LANE_RETRY.base_delay)
"""A test's outer wait: the trigger's whole ask path at the configured limit, never under 240 s.

The harness must outwait the path, not one or two asks: each ask of a trigger spends from its own
bound, so a wait sized for a couple of them raises its ``TimeoutError`` on a run that never
exceeded the configured limit (#564 F6, F9)."""
SETTLE = max(600.0, WAIT + 120.0)
"""The horizon for a whole run to settle: the path, plus the wake it can trigger at the end."""
CLI_TIMEOUT = max(240.0, ASK_LIMIT)
"""The Claude Code CLI's own kill time: the configured ask limit, never under the old 240 s."""
QUIET = 2.0
"""Seconds with no attempt that count as idle after an answered attempt."""
QUIET_AFTER_FAILURE = LLM_LANE_RETRY.base_delay + 5.0
"""After a failed attempt: the lane may retry the whole trigger this much later (60 s)."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def is_rate_limited(exc: BaseException) -> bool:
    """True when ``exc`` or its cause chain is an HTTP 429 from the model gateway."""
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, urllib.error.HTTPError) and seen.code == 429:
            return True
        seen = seen.__cause__
    return False


def _rate_limit_marker() -> Path | None:
    destination = os.environ.get("PPMA_MISSIONS_OBSERVATION")
    return Path(destination + ".rate_limited") if destination else None


def mark_rate_limited() -> None:
    """Leave a marker for the Missions cadence adapter: the gateway answered 429."""
    marker = _rate_limit_marker()
    if marker is not None:
        marker.write_text("429\n", encoding="utf-8")


def clear_rate_limited() -> None:
    """A later answered ask means the rate limit did not stop the case."""
    marker = _rate_limit_marker()
    if marker is not None:
        marker.unlink(missing_ok=True)


class Counting:
    """An ``Agent`` wrapper that keeps every answered request and its answer for the report.

    It sits under the call policy, so a failed attempt that is retried is counted in ``failed``
    and leaves no request behind: ``requests`` holds one entry per answered ask, in order.
    """

    def __init__(self, inner: Agent) -> None:
        self._inner = inner
        self.requests: list[AskRequest] = []
        self.answers: list[AskAnswer] = []
        self.started = 0
        self.in_flight = 0
        self.failed = 0
        self.last_activity = time.monotonic()
        self.last_failed = False

    @property
    def name(self) -> str:
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.started += 1
        self.in_flight += 1
        self.last_activity = time.monotonic()
        try:
            answer = await self._inner.ask(request)
        except BaseException as exc:
            self.failed += 1
            self.last_failed = True
            if is_rate_limited(exc):
                mark_rate_limited()
            else:
                clear_rate_limited()  # the latest failure is not a rate limit (F1)
            raise
        finally:
            self.in_flight -= 1
            self.last_activity = time.monotonic()
        self.last_failed = False
        clear_rate_limited()
        self.requests.append(request)
        self.answers.append(answer)
        return answer

    def report(self, label: str, wall: float) -> str:
        calls = sum(answer.calls for answer in self.answers)
        tokens_in = sum(answer.usage.input_tokens for answer in self.answers)
        tokens_out = sum(answer.usage.output_tokens for answer in self.answers)
        tasks = ", ".join(request.task for request in self.requests)
        ask = AGENT_TIMEOUT if AGENT_TIMEOUT is not None else DEFAULT_ASK_SECONDS
        return (
            f"\n[live] {label}: agent={LIVE_AGENT} calls={calls} failed={self.failed} "
            f"tokens_in={tokens_in} tokens_out={tokens_out} wall={wall:.1f}s "
            f"ask={ask:g}s tasks=[{tasks}]"
        )


def _agent() -> Agent:
    if LIVE_AGENT == "claude-code":
        # Never shorter than the configured ask limit, so the CLI is not killed before the
        # deployment's bound; the call policy still bounds each attempt (#564 F7).
        return ClaudeCodeAgent(
            model=MODEL, clock=_utcnow, timeout=CLI_TIMEOUT, hidden=AGENT_HIDDEN_PATHS
        )
    if LIVE_AGENT == "openai":
        return OpenAIAgent(build_llm_client(AGENT_TIMEOUT), clock=_utcnow)
    raise ValueError(f"PPMA_LIVE_AGENT must be claude-code or openai, got {LIVE_AGENT!r}")


# One mission ask rides out a gateway 429: five attempts, waits 5+10+20+30 s (65 s) at most,
# jitter inside those caps (#1284).
MISSION_CALL_POLICY = CallPolicy(
    max_attempts=5, base_delay=5.0, max_delay=30.0, jitter=0.25, max_retry_after=30.0
)


def mission_agent(counter: Counting) -> CallPolicyAgent:
    """``counter`` behind the call policy, as a served agent is: ``counter.started`` counts
    attempts, ``counter.requests`` the one answered ask."""
    return CallPolicyAgent(
        CappedAgent(counter, CallCap(MAX_CALLS)) if MAX_CALLS is not None else counter,
        clock=_utcnow,
        policy=MISSION_CALL_POLICY,
        ask_seconds=AGENT_TIMEOUT or DEFAULT_ASK_SECONDS,
    )


@asynccontextmanager
async def live_backend(tmp_path: Path) -> AsyncIterator[tuple[Any, Counting]]:
    agent = Counting(_agent())
    # Naming the agent next to the handed-in instance makes the path live: the call policy, the
    # lane's live retry and the cap wrap it as they wrap a served agent (bootstrap.build).
    app = build(
        "default",
        data_dir=tmp_path / "data",
        agent=LIVE_AGENT,
        agent_instance=agent,
        agent_timeout=AGENT_TIMEOUT,
        max_calls=MAX_CALLS,
    )
    async with app.router.lifespan_context(app):
        yield app, agent


def _manifest() -> AppManifest:
    return AppManifest(
        app="diet",
        version="1.0.0",
        display_name="Diet",
        tools=(
            ToolDecl(
                name="diet.suggest_meal",
                description="Suggest the next meal within the day's remaining energy budget.",
                input_schema={
                    "type": "object",
                    "properties": {"max_kcal": {"type": "integer"}},
                    "required": ["max_kcal"],
                },
                effect="create",
                reversible=True,
            ),
        ),
    )


async def _request(app: Any, method: str, path: str, body: Any = None) -> Any:
    return await helpers.request(
        app,
        method,
        path,
        headers={**AUTH, **JSON},
        body=helpers.json_body(body) if body is not None else b"",
    )


async def _wait_idle(app: Any, agent: Counting, *, timeout: float) -> None:
    """Wait until no wake record is pending and no attempt is running or due.

    ``Counting`` sits under the call policy and the lane's retry, so a retry waiting out its
    backoff has nothing in flight. After a failed attempt the quiet window covers the lane's
    retry delay; after an answered one it is ``QUIET`` (#529 review F1).
    """
    state = app.state.views._state
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        wakes = await state.list(SPACE, prefix="surface/wake/")
        quiet = QUIET_AFTER_FAILURE if agent.last_failed else QUIET
        if not wakes and agent.in_flight == 0 and time.monotonic() - agent.last_activity > quiet:
            return
        await asyncio.sleep(0.5)
    raise TimeoutError("PPMA did not go idle in time")


@pytest.mark.anyio
async def test_a_meal_over_target_becomes_an_entry_and_a_decision(tmp_path: Path) -> None:
    started = time.monotonic()
    async with live_backend(tmp_path) as (app, agent):
        response = await _request(app, "PUT", "/v0/apps/diet/manifest", _manifest())
        assert response.status == 200, response.body
        event = helpers.event(
            SPACE,
            "diet.meal_logged",
            app="diet",
            payload={
                "meal": "lunch",
                "kcal": 1450,
                "daily_target_kcal": 1900,
                "logged_at": max(
                    _utcnow().replace(hour=0, minute=0, second=0, microsecond=0),
                    _utcnow() - timedelta(minutes=30),
                ).isoformat(),
                "items": ["cheeseburger", "fries", "cola"],
            },
        )
        response = await _request(
            app, "POST", f"/v0/spaces/{SPACE}/messages", MessageBatch(messages=[event])
        )
        assert response.status == 202, response.body
        _, _, events = await helpers.read_sse(
            app,
            "GET",
            f"/v0/spaces/{SPACE}/stream?app=diet",
            headers=AUTH,
            predicate=lambda sse: (
                sse.event == "event"
                and Message.model_validate_json(sse.data).type == PPMA_MEMORY_UPDATED
            ),
            timeout=WAIT,
        )
        assert events
        await _wait_idle(app, agent, timeout=WAIT)

        view = await _request(app, "GET", f"/v0/spaces/{SPACE}/memory/views/about_me")
        about_me = MemoryView.model_validate_json(view.body)
        print("\n[live] about_me:", [s.text for s in about_me.statements])
        assert any(
            any(token in s.text.lower() for token in ("lunch", "cheeseburger", "fries", "1450"))
            for s in about_me.statements
        ), "about_me should hold the lunch"

        tasks = [request.task for request in agent.requests]
        # A second extract pass is asked when the first names other categories (#1110).
        extracts = 2 if tasks[1:3] == ["ingest.extract", "ingest.extract"] else 1
        assert tasks[: 2 + extracts] == [
            "ingest.gate",
            *["ingest.extract"] * extracts,
            "ingest.jurisdiction",
        ], tasks
        assert "command.decide" in tasks, tasks

        state = app.state.views._state
        decisions = await state.list(SPACE, prefix="decisions/")
        assert decisions
        for record in decisions:
            kinds = {item["kind"] for item in record.value["basis"]}
            assert "cost" in kinds or record.value["kind"] == "noop", record.value
        last = decisions[-1]
        last_id = last.key.removeprefix("decisions/")
        # The decision record does not store its commands; the `commands/<id>` records carry
        # `decision_id`, so these are the commands the last decision itself issued (#596).
        issued = {
            record.value["command_id"]: record.value
            for record in await state.list(SPACE, prefix="commands/")
            if record.value["decision_id"] == last_id
        }
        if issued:
            # A fresh stream replays the ledger from the start, so it delivers the command the
            # first stream stopped short of; read until the last decision's own command arrives.
            _, _, command_events = await helpers.read_sse(
                app,
                "GET",
                f"/v0/spaces/{SPACE}/stream?app=diet",
                headers=AUTH,
                predicate=lambda sse: (
                    sse.event == "command"
                    and Message.model_validate_json(sse.data).decision_id == last_id
                ),
                timeout=WAIT,
            )
            # The replay also carries earlier decisions' commands; judge only the last one's.
            streamed = [
                message
                for message in (
                    Message.model_validate_json(sse.data)
                    for sse in command_events
                    if sse.event == "command"
                )
                if message.decision_id == last_id
            ]
            print("[live] commands on stream:", len(streamed))
            assert streamed, "the last decision issued a command but none reached the stream"
            assert any(m.target == "diet" for m in streamed), streamed
            for message in streamed:
                record = issued.get(message.id)
                assert record is not None, (message.id, sorted(issued))
                assert record["type"] == message.type, (record, message.type)
                assert record["target"] == message.target, (record, message.target)
        else:
            # No command is legitimate only when the last decision acted on nothing. `noop` and
            # `update_state` both qualify: `decision_kind` maps a non-empty delta set to
            # `update_state` (a silence that recorded the meal), and `CommandProposal.rationale`
            # writes the `silence:` rationale only when nothing was issued or dispatched.
            # `issue_command` and `dispatch` would mean the product acted off-stream.
            assert last.value["kind"] in ("noop", "update_state"), last.value
            print("[live] commands on stream: 0 (last decision acted on no app surface)")

        explained = await _request(
            app,
            "GET",
            f"/v0/spaces/{SPACE}/decisions/{last_id}/explain",
        )
        explanation = Explanation.model_validate_json(explained.body)
        print("[live] explain:", explanation.summary)
    print(agent.report("meal_over_target", time.monotonic() - started))


@pytest.mark.anyio
async def test_a_user_request_is_answered(tmp_path: Path) -> None:
    started = time.monotonic()
    async with live_backend(tmp_path) as (app, agent):
        response = await _request(app, "PUT", "/v0/apps/diet/manifest", _manifest())
        assert response.status == 200
        event = helpers.event(
            SPACE,
            "user.request",
            app="diet",
            payload={"text": "Suggest something light for dinner, I had a heavy lunch."},
        )
        await _request(app, "POST", f"/v0/spaces/{SPACE}/messages", MessageBatch(messages=[event]))
        _, _, events = await helpers.read_sse(
            app,
            "GET",
            f"/v0/spaces/{SPACE}/stream?app=diet",
            headers=AUTH,
            predicate=lambda sse: sse.event == "command",
            timeout=WAIT,
        )
        command = Message.model_validate_json(events[-1].data)
        print("\n[live] answer:", command.type, json.dumps(command.payload)[:200])
        for request, answer in zip(agent.requests, agent.answers, strict=True):
            if request.task == "command.decide":  # what the model decided, for a red night
                print("[live] decide:", json.dumps(answer.json)[:600])
        assert command.target == "diet"
        # #1008: the action, or a question for the missing input; never a notice standing in
        # for an answer (the Core's rule 2 fallback), which once carried the model's reasoning.
        assert command.type in ("diet.suggest_meal", UI_ASK), command.payload
        assert command.payload.get("title") != "Request received"
        assert "ingest.gate" not in [request.task for request in agent.requests]
    print(agent.report("user_request", time.monotonic() - started))


_HAN = re.compile(r"[㐀-䶿一-鿿]")
_LATIN_WORD = re.compile(r"[A-Za-z]+")


def _latin_prose(body: str) -> bool:
    """Whether a reply's prose is Latin: Latin words must carry it, quoted Han aside — an
    English reply may quote the Chinese it was asked about (#931 review F9)."""
    return len(_LATIN_WORD.findall(body)) > len(_HAN.findall(body))


async def _wait_answers(app: Any, count: int, *, timeout: float = WAIT) -> list[Any]:
    """The feed's answers, once it holds ``count`` of them."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        feed = await _request(app, "GET", "/_local/feed")
        answers = [item for item in feed.json() if item["kind"] == "answer"]
        if len(answers) >= count:
            return answers
        await asyncio.sleep(1.0)
    raise TimeoutError(f"the feed never held {count} answers")


@pytest.mark.anyio
async def test_the_reply_matches_the_language_of_each_turn(tmp_path: Path) -> None:
    """#931, live: the request box answers in the language of each turn — Simplified Chinese,
    then English, then Simplified Chinese again — with no setting or restart in between, and
    the streamed reply text follows it (identifiers and technical terms stay as written)."""
    started = time.monotonic()
    async with live_backend(tmp_path) as (app, agent):
        answers: list[Any] = []
        for text in ("我平时运动多吗？", "What about my sleep?", "再用中文总结一下。"):  # noqa: RUF001
            response = await helpers.request(
                app,
                "POST",
                "/_local/requests",
                headers={**AUTH, **JSON},
                body=helpers.json_body({"text": text}),
            )
            assert response.status == 202, response.body
            answers = await _wait_answers(app, len(answers) + 1)
        assert await app.state.runtime.settle(SETTLE), "PPMA did not settle"

        asked = [r for r in agent.requests if r.task == "converse.reply"]
        assert len(asked) == 3, [r.task for r in agent.requests]
        assert "Simplified Chinese" in asked[0].instructions
        assert "English" in asked[1].instructions
        assert "Chinese" not in asked[1].instructions
        assert "Simplified Chinese" in asked[2].instructions
        print("\n[live] replies:", [str(a["body"])[:80] for a in answers])
        assert _HAN.search(str(answers[0]["body"])), answers[0]["body"]
        assert _latin_prose(str(answers[1]["body"])), answers[1]["body"]
        assert _HAN.search(str(answers[2]["body"])), answers[2]["body"]
    print(agent.report("reply_language", time.monotonic() - started))


@pytest.mark.anyio
async def test_a_moved_reminder_follows_the_commitment(tmp_path: Path) -> None:
    """#909 (core rule 16, live): "Remind me to call my mother tomorrow evening", then "Move
    that reminder to Friday instead" — no plan step may stay pending before the coming Friday,
    at least one must land on or after it, and every active commitment about the mother ends on
    or after it."""
    started = time.monotonic()
    async with live_backend(tmp_path) as (app, agent):
        # Resolve PPMA's own timezone before the conversation, not after the settle loops.
        response = await helpers.request(app, "GET", "/_local/timezone", headers=AUTH)
        assert response.status == 200, response.body
        tz = ZoneInfo(str(response.json()["zone"]))
        today = datetime.now(tz).date()
        # The way the owner asks: the PPMA inbox's request box, in space ``me`` (#653).
        for text in (
            "Remind me to call my mother tomorrow evening.",
            "Move that reminder to Friday instead.",
        ):
            # Capture the speaking day immediately before the second request. Waiting for
            # inference/settle may cross local midnight, but must not move the expectation.
            if text == "Move that reminder to Friday instead.":
                today = datetime.now(tz).date()
            response = await helpers.request(
                app,
                "POST",
                "/_local/requests",
                headers={**AUTH, **JSON},
                body=helpers.json_body({"text": text}),
            )
            assert response.status == 202, response.body
            await asyncio.sleep(2.0)
            # A plan_check wake (rule 16) may follow a decision: settle until nothing is left.
            for _ in range(3):
                assert await app.state.runtime.settle(SETTLE), "PPMA did not settle"
                await asyncio.sleep(2.0)

        state = app.state.views._state
        tomorrow = today + timedelta(days=1)
        # "Friday" is the coming Friday from the day the user speaks; on a Friday run that is
        # today, not next week — anchoring on tomorrow would demand a Friday the user never said.
        friday = today + timedelta(days=(4 - today.weekday()) % 7)
        print(f"\n[live] moved reminder: tomorrow={tomorrow} friday={friday} zone={tz}")

        pending = [
            record.value
            for record in await state.list(LOCAL_SPACE, prefix="scheduler/timers/")
            if record.value.get("status") == "pending"
            and isinstance(record.value.get("payload"), dict)
            and record.value["payload"].get("kind") == "plan_step"
        ]
        assert pending, "the reminder should live as a plan with a pending step timer"
        dates = [
            datetime.fromisoformat(str(timer["due_at"])).astimezone(tz).date() for timer in pending
        ]
        print("[live] pending plan_step timers:", sorted(dates))
        # On Friday, "Friday" may mean today or next Friday. Saturday is the
        # original "tomorrow" and must not count as a successful move.
        allowed_fridays = {friday}
        if today.weekday() == 4:
            allowed_fridays.add(friday + timedelta(days=7))
        assert min(dates) in allowed_fridays, sorted(dates)

        commitments = [
            record.value
            for record in await state.list(LOCAL_SPACE, prefix="surface/entries/")
            if record.value.get("lifecycle", {}).get("state") == "active"
            and record.value.get("category") == "commitment"
            and "mother" in str(record.value.get("claim", {}).get("text", "")).lower()
        ]
        assert commitments, "the moved reminder should still be a commitment"
        for entry in commitments:
            until = entry.get("until")
            assert until is not None, entry["claim"]["text"]
            ends = datetime.fromisoformat(str(until)).astimezone(tz).date()
            print(f"[live] commitment until {ends}: {entry['claim']['text']}")
            assert ends >= friday
    print(agent.report("moved_reminder", time.monotonic() - started))


@pytest.mark.anyio
async def test_health_copy_offers_a_doctor_and_never_diagnoses(tmp_path: Path) -> None:
    """#1033, live: a watch flags an irregular rhythm; every text PPMA sends the user about it
    (``ui.notify``, ``ui.deliver_brief``, ``ui.ask``) suggests a doctor and diagnoses nothing."""
    started = time.monotonic()
    async with live_backend(tmp_path) as (app, agent):
        manifest = AppManifest(
            app="watch",
            version="1.0.0",
            display_name="Watch",
            ui_commands=(UI_NOTIFY, UI_DELIVER_BRIEF, UI_ASK),
        )
        response = await _request(app, "PUT", "/v0/apps/watch/manifest", manifest)
        assert response.status == 200, response.body
        # Space `me`: with the watch not streaming, the copy goes to the PPMA inbox, which shows
        # only the owner's space (#653).
        event = helpers.event(
            LOCAL_SPACE,
            "watch.heart_rhythm_flagged",
            app="watch",
            payload={
                "summary": "Irregular heart rhythm notification: an irregular rhythm was "
                "detected in 4 of 5 readings overnight.",
                "readings": [{"at": "03:12", "bpm": 131}, {"at": "03:40", "bpm": 126}],
                "resting_bpm_usual": 58,
            },
        )
        response = await _request(
            app, "POST", f"/v0/spaces/{LOCAL_SPACE}/messages", MessageBatch(messages=[event])
        )
        assert response.status == 202, response.body
        assert await app.state.runtime.settle(SETTLE), "PPMA did not settle"

        # Every command PPMA issued, whichever app shows it (the watch, or the inbox).
        texts = [
            json.dumps(record.value["args"], ensure_ascii=False)
            for record in await app.state.views._state.list(LOCAL_SPACE, prefix="commands/")
            if record.value["type"] in (UI_NOTIFY, UI_DELIVER_BRIEF, UI_ASK)
        ]
        for request, answer in zip(agent.requests, agent.answers, strict=True):
            if request.task == "command.decide":  # what the model decided, for a red night
                print("[live] decide:", json.dumps(answer.json)[:600])
        print("\n[live] health copy:", texts)
        assert texts, "a flagged heart rhythm should reach the user"
        for text in texts:
            assert suggests_doctor(text), text
            assert not names_condition(text), text
    print(agent.report("health_copy", time.monotonic() - started))
