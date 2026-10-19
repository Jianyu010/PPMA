"""Claiming an issue for PPMA and giving it back (ADR-0039 point 6): the race and the release."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, ManualClock
from ppma_bridge.sdk.dialogs import NullAsker

from ppma_code.app import CodeApp
from ppma_code.github import GitHubError
from ppma_code.holders import CLAIMED
from ppma_code.main import check
from ppma_code.manifest import APP, MANIFEST, manifest
from ppma_code.sensor import Sensor
from ppma_code.tools import Tools
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import ActsAs, ToolHolding

NOW = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)
ME = "owner"
BOT = "ppma-bot"
ISSUE = {"repo": "o/r", "number": 8}


def labels(github: Any, number: int = 8) -> list[str]:
    hit = next(h for h in github.hits if h["number"] == number)
    return [x["name"] for x in hit["labels"]]


def assignees(github: Any, number: int = 8) -> list[str]:
    hit = next(h for h in github.hits if h["number"] == number)
    return [a["login"] for a in hit["assignees"]]


def markers(github: Any, number: int = 8) -> list[str]:
    return [c["body"] for c in github.comments.get(("issues", number), [])]


def test_the_claim_tools_are_tagged_and_acts_as_follows_the_token() -> None:
    claim, release = MANIFEST.tool("code.claim_issue"), MANIFEST.tool("code.release_claim")
    assert claim is not None
    assert release is not None
    assert (claim.holding, claim.default_threshold) == (ToolHolding.CLAIM, 0.8)
    assert release.holding == ToolHolding.RELEASE
    assert MANIFEST.acts_as == ActsAs.USER
    assert manifest(ActsAs.OWN_ACCOUNT).acts_as == ActsAs.OWN_ACCOUNT


@pytest.mark.anyio
async def test_a_claim_with_the_users_token_is_a_marked_comment_and_the_label(
    github: Any,
) -> None:
    github.hit(8, pr=False, author="alice")
    tools = Tools(github.client())
    status, result = await tools.run("claim_issue", ISSUE, "cmd1")
    assert status == "executed"
    assert result == {
        "claimed": True,
        "work": "code://github/o/r/issues/8",
        "via": "label",
        "command": "cmd1",
    }
    assert labels(github) == [CLAIMED]
    assert "<!-- ppma-claim command=cmd1 -->" in markers(github)[0]
    assert tools.claims["o/r#8"].via == "label"
    # claiming again is a no-op; the state survives a restart
    assert (await tools.run("claim_issue", ISSUE, "cmd2"))[0] == "executed"
    assert len(markers(github)) == 1
    again = Tools(github.client())
    again.load(json.loads(json.dumps(tools.dump())))
    assert again.claims == tools.claims


@pytest.mark.anyio
async def test_a_claim_with_ppmas_own_account_assigns_it(github: Any) -> None:
    github.hit(8, pr=False, author="alice")
    tools = Tools(github.client(), github.client("acting"), BOT)
    status, result = await tools.run("claim_issue", ISSUE, "cmd1")
    assert (status, result["via"]) == ("executed", "assign")
    assert assignees(github) == [BOT]
    assert markers(github) == []
    assert labels(github) == []


@pytest.mark.anyio
async def test_an_earlier_marker_wins_the_race_and_ppmas_claim_is_undone(github: Any) -> None:
    github.hit(8, pr=False, author="alice")

    def other_ppma(_: str) -> None:  # another install claimed a second before
        body = "PPMA is working on this issue.\n\n<!-- ppma-claim command=theirs -->"
        github.comment(8, body, at="2026-10-19T09:00:04Z", author="lin")

    github.race = other_ppma
    tools = Tools(github.client())
    status, reason = await tools.run("claim_issue", ISSUE, "cmd1")
    assert status == "rejected"
    assert reason == "another PPMA (lin) claimed o/r#8 first."
    assert [m for m in markers(github) if "cmd1" in m] == []  # PPMA's comment is deleted
    assert "o/r#8" not in tools.claims


@pytest.mark.anyio
async def test_a_tie_goes_against_ppma(github: Any) -> None:
    github.hit(8, pr=False, author="alice")
    github.race = lambda _: github.comment(
        8, "<!-- ppma-claim command=theirs -->", at=github.now, author="lin"
    )
    assert (await Tools(github.client()).run("claim_issue", ISSUE, "cmd1"))[0] == "rejected"


@pytest.mark.anyio
async def test_ppmas_claim_wins_over_a_later_one(github: Any) -> None:
    github.hit(8, pr=False, author="alice")
    github.race = lambda _: github.comment(
        8, "<!-- ppma-claim command=theirs -->", at="2026-10-19T09:00:09Z", author="lin"
    )
    assert (await Tools(github.client()).run("claim_issue", ISSUE, "cmd1"))[0] == "executed"


@pytest.mark.anyio
async def test_an_earlier_assignment_or_label_wins_the_race(github: Any) -> None:
    github.hit(8, pr=False, author="alice")

    def bob_takes_it(_: str) -> None:
        hit = next(h for h in github.hits if h["number"] == 8)
        hit["assignees"].append({"login": "bob"})
        github.event(8, "assigned", "2026-10-19T09:00:01Z", assignee="bob")

    github.race = bob_takes_it
    tools = Tools(github.client())
    assert await tools.run("claim_issue", ISSUE, "cmd1") == (
        "rejected",
        "bob claimed o/r#8 first.",
    )

    github.hit(9, pr=False, author="alice")

    def labelled(_: str) -> None:  # someone labelled it between PPMA's check and its write
        hit = next(h for h in github.hits if h["number"] == 9)
        hit["labels"].append({"name": CLAIMED})
        github.event(9, "labeled", "2026-10-19T09:00:01Z", label=CLAIMED)

    github.race = labelled
    status, reason = await tools.run("claim_issue", {"repo": "o/r", "number": 9}, "cmd2")
    assert (status, reason) == ("rejected", f"bob ({CLAIMED}) claimed o/r#9 first.")
    assert labels(github, 9) == [CLAIMED]  # the winner's label stays


@pytest.mark.anyio
async def test_ppmas_account_loses_to_an_earlier_marker_and_is_unassigned(github: Any) -> None:
    github.hit(8, pr=False, author="alice")
    github.race = lambda _: github.comment(
        8, "<!-- ppma-claim command=theirs -->", at="2026-10-19T09:00:01Z", author="lin"
    )
    tools = Tools(github.client(), github.client("acting"), BOT)
    assert (await tools.run("claim_issue", ISSUE, "cmd1"))[0] == "rejected"
    assert assignees(github) == []


@pytest.mark.anyio
async def test_an_assignment_github_ignored_is_no_claim(github: Any) -> None:
    github.hit(8, pr=False, author="alice")

    def no_access(_: str) -> None:  # GitHub drops an assignee without access
        hit = next(h for h in github.hits if h["number"] == 8)
        hit["assignees"] = []

    github.race = no_access
    tools = Tools(github.client(), github.client("acting"), BOT)
    status, reason = await tools.run("claim_issue", ISSUE, "cmd1")
    assert status == "rejected"
    assert "did not assign" in reason


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("hit", "why"),
    [
        ({"assignees": (ME,)}, "You are assigned"),
        ({"assignees": ("bob",)}, "assigned to bob"),
        ({"labels": (CLAIMED,)}, "claimed already"),
        ({"state": "closed"}, "closed"),
        ({"pr": True}, "pull request"),
    ],
)
async def test_held_closed_or_pull_requests_are_never_claimed(
    github: Any, hit: dict[str, Any], why: str
) -> None:
    github.hit(8, **{"pr": False, "author": "alice", **hit})
    status, reason = await Tools(github.client()).run("claim_issue", ISSUE, "cmd1")
    assert status == "rejected"
    assert why in reason
    assert [w for w in github.writes if w[0] in {"comment", "label", "assign"}] == []


@pytest.mark.anyio
async def test_the_cores_args_name_the_work_uri(github: Any) -> None:
    github.hit(8, pr=False, author="alice")
    tools = Tools(github.client())
    work = {"work": "code://github/o/r/issues/8"}
    status, result = await tools.run("claim_issue", work, "cmd1")
    assert (status, result["work"]) == ("executed", work["work"])
    assert (await tools.run("release_claim", work))[0] == "executed"
    for bad in (
        {"work": "code://github/o/r/pulls/8"},
        {"work": "code://github/o/r/issues/8", "number": 9},
        {},
    ):
        assert (await tools.run("claim_issue", bad, "cmd2"))[0] == "rejected"
    schema = MANIFEST.tool("code.claim_issue")
    assert schema is not None
    validate = jsonschema.Draft202012Validator(schema.input_schema)
    assert validate.is_valid(work)
    assert validate.is_valid(ISSUE)
    assert not validate.is_valid({})


@pytest.mark.anyio
async def test_a_failed_label_write_leaves_no_marker_to_beat_a_later_claim(github: Any) -> None:
    github.hit(8, pr=False, author="alice")
    github.fail_label = True
    tools = Tools(github.client())
    with pytest.raises(GitHubError):
        await tools.run("claim_issue", ISSUE, "cmd1")
    assert markers(github) == []  # the marker comment is deleted again
    github.fail_label = False
    assert (await tools.run("claim_issue", ISSUE, "cmd2"))[0] == "executed"


@pytest.mark.anyio
async def test_a_race_that_cannot_be_read_back_is_undone(github: Any) -> None:
    github.hit(8, pr=False, author="alice")
    github.fail_events = 1  # the read-back fails; the undo can read whose label it is
    tools = Tools(github.client())
    with pytest.raises(GitHubError):
        await tools.run("claim_issue", ISSUE, "cmd1")
    assert markers(github) == []  # nothing of PPMA's is left that no record knows of
    assert labels(github) == []
    assert (await tools.run("claim_issue", ISSUE, "cmd2"))[0] == "executed"

    github.hit(9, pr=False, author="alice")
    github.fail_events = 2  # and whose label it is cannot be told either: it stays
    with pytest.raises(GitHubError):
        await tools.run("claim_issue", {"repo": "o/r", "number": 9}, "cmd3")
    assert markers(github, 9) == []
    assert labels(github, 9) == [CLAIMED]


@pytest.mark.anyio
async def test_undoing_a_failed_claim_leaves_a_rivals_label(github: Any) -> None:
    github.hit(8, pr=False, author="alice")

    def rival_labels(_: str) -> None:  # right after PPMA's comment, then PPMA's label fails
        hit = next(h for h in github.hits if h["number"] == 8)
        hit["labels"].append({"name": CLAIMED})
        github.event(8, "labeled", github.now, actor="lin", label=CLAIMED)
        github.fail_label = True

    github.race = rival_labels
    with pytest.raises(GitHubError):
        await Tools(github.client()).run("claim_issue", ISSUE, "cmd1")
    assert markers(github) == []
    assert labels(github) == [CLAIMED]  # lin's claim stands


@pytest.mark.anyio
async def test_the_race_is_read_from_the_newest_pages_of_a_busy_issue(github: Any) -> None:
    github.hit(8, pr=False, author="alice")
    for n in range(650):  # older than PPMA's claim, past five pages
        github.event(8, "labeled", "2026-10-01T00:00:00Z", label=f"x{n}")
        github.comment(8, f"chat {n}", at="2026-10-01T00:00:00Z")
    status, _ = await Tools(github.client()).run("claim_issue", ISSUE, "cmd1")
    assert status == "executed"


@pytest.mark.anyio
async def test_a_rivals_label_in_the_same_second_loses_ppma_the_tie(github: Any) -> None:
    github.hit(8, pr=False, author="alice")

    def labelled(_: str) -> None:  # the rival's label lands first; PPMA's own is a no-op
        hit = next(h for h in github.hits if h["number"] == 8)
        hit["labels"].append({"name": CLAIMED})
        github.event(8, "labeled", github.now, actor="lin", label=CLAIMED)

    github.race = labelled
    status, reason = await Tools(github.client()).run("claim_issue", ISSUE, "cmd1")
    assert status == "rejected"
    assert reason == f"lin ({CLAIMED}) claimed o/r#8 first."


@pytest.mark.anyio
async def test_a_label_removed_since_is_no_rival(github: Any) -> None:
    github.hit(8, pr=False, author="alice")
    tools = Tools(github.client())
    github.now = "2026-10-19T08:00:00Z"
    assert (await tools.run("claim_issue", ISSUE, "cmd1"))[0] == "executed"
    assert (await tools.run("release_claim", ISSUE))[0] == "executed"
    github.now = "2026-10-19T09:00:05Z"
    assert (await tools.run("claim_issue", ISSUE, "cmd2"))[0] == "executed"  # claimed again


@pytest.mark.anyio
async def test_ppmas_account_assigned_already_is_its_claim(github: Any) -> None:
    github.hit(8, pr=False, author="alice", assignees=(BOT,))  # its event long gone
    tools = Tools(github.client(), github.client("acting"), BOT)
    status, result = await tools.run("claim_issue", ISSUE, "cmd1")
    assert (status, result["via"]) == ("executed", "assign")
    assert assignees(github) == [BOT]
    assert [w for w in github.writes if w[0] in {"assign", "unassign"}] == []


@pytest.mark.anyio
async def test_release_removes_only_ppmas_own_claim(github: Any) -> None:
    github.hit(8, pr=False, author="alice")
    tools = Tools(github.client())
    assert (await tools.run("release_claim", ISSUE))[0] == "rejected"  # PPMA holds none
    await tools.run("claim_issue", ISSUE, "cmd1")
    github.comment(8, "a reply", at="2026-10-19T09:01:00Z", author="bob")
    status, result = await tools.run("release_claim", ISSUE)
    assert (status, result) == (
        "executed",
        {"released": True, "work": "code://github/o/r/issues/8"},
    )
    assert markers(github) == ["a reply"]
    assert labels(github) == []
    assert tools.claims == {}


@pytest.mark.anyio
async def test_release_keeps_the_label_of_someone_assigned(github: Any) -> None:
    github.hit(8, pr=False, author="alice")
    tools = Tools(github.client())
    await tools.run("claim_issue", ISSUE, "cmd1")
    next(h for h in github.hits if h["number"] == 8)["assignees"].append({"login": ME})
    assert (await tools.run("release_claim", ISSUE))[0] == "executed"
    assert labels(github) == [CLAIMED]


@pytest.mark.anyio
async def test_release_with_ppmas_account_unassigns_it(github: Any) -> None:
    github.hit(8, pr=False, author="alice")
    tools = Tools(github.client(), github.client("acting"), BOT)
    await tools.run("claim_issue", ISSUE, "cmd1")
    assert (await tools.run("release_claim", ISSUE))[0] == "executed"
    assert assignees(github) == []


class North:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def reply(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/messages"):
            self.messages += json.loads(request.content)["messages"]
            return httpx.Response(202, json={"accepted": [], "duplicates": []})
        return httpx.Response(404)


def claim_command(confidence: float, number: int = 8) -> Message:
    return Message(
        id=new_ulid(NOW),
        kind=Kind.COMMAND,
        type="code.claim_issue",
        space="me",
        source=Source(app="ppma", app_version="0"),
        target=APP,
        occurred_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        confidence=confidence,
        rationale="test",
        decision_id=new_ulid(NOW),
        payload={"work": f"code://github/o/r/issues/{number}"},  # as the Core sends it
    )


@pytest.mark.anyio
async def test_a_claim_command_names_itself_on_the_hold_it_made(
    tmp_path: Path, github: Any
) -> None:
    github.hit(8, pr=False, author="alice")
    github.hit(9, pr=False, author="alice")
    north = North()
    client = ContractClient(
        "http://127.0.0.1:8765",
        "app-token",
        space="me",
        app=APP,
        transport=httpx.MockTransport(north.reply),
    )
    clock = ManualClock(NOW)
    runtime = AppRuntime(MANIFEST, client, tmp_path / "app.db", clock=clock)
    app = CodeApp(
        runtime, Sensor([], github.client(), clock.now), Tools(github.client()), NullAsker(), clock
    )

    def holders() -> list[tuple[str, str, str | None]]:
        found = [m for m in north.messages if m["type"] == "app.holder"]
        return [
            (m["payload"]["work"][-1], m["payload"]["holder"], m["causation_id"]) for m in found
        ]

    try:
        await app.poll_once()
        await runtime.deliver_outbox()
        assert holders() == [("8", "none", None), ("9", "none", None)]

        asked = claim_command(0.7)  # below the claim tool's 0.8: the user is asked
        await runtime._handle_command(asked)
        assert runtime.recorded_outcome(asked.id) is None
        assert [w for w in github.writes if w[0] == "comment"] == []

        claim = claim_command(0.9)
        await runtime._handle_command(claim)
        outcome = runtime.recorded_outcome(claim.id)
        assert outcome is not None
        assert outcome.payload["status"] == "executed"
        github.race = lambda _: github.comment(
            9, "<!-- ppma-claim command=theirs -->", at="2026-10-19T09:00:01Z", author="lin"
        )
        lost = claim_command(0.9, number=9)
        await runtime._handle_command(lost)
        outcome = runtime.recorded_outcome(lost.id)
        assert outcome is not None
        assert outcome.payload["status"] == "failed"  # rejected once the SDK has it (#551)
        assert "lin" in outcome.payload["detail"]

        for number in (8, 9):  # both issues moved on GitHub
            next(h for h in github.hits if h["number"] == number)["updated_at"] = (
                "2026-10-19T09:00:05Z"
            )
        north.messages.clear()
        await app.poll_once()
        await runtime.deliver_outbox()
        assert ("8", "user", claim.id) in holders()  # the Core reads it as PPMA's
        assert all(cause is None for number, _, cause in holders() if number == "9")
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_check_shows_how_ppma_appears(github: Any) -> None:
    assert (await check([], github.client()))["acts_as"] == "user"
    report = await check([], github.client(), github.client("acting"))
    assert (report["acts_as"], report["ppma_account"]) == ("own_account", BOT)
    same = await check([], github.client(), github.client())  # the user's own token again
    assert same["acts_as"] == "user"
    assert "ppma_account" not in same
