"""Scenario entrypoint: a confirmed publication is exactly one draft matching its preview (#2051).

Assembled product loop on the fake models: the Feed's confirmation previews the mission.patch the
PR will carry, named by its content digest; the owner's allow delivers exactly once and the
target withholds one draft, which the Feed then names for activation; an unauthenticated confirm
or promote, or a stale digest, never publishes; a restarted runtime service over the same
committed stores discovers the recorded delivery instead of creating a second PR.
"""

import hashlib
from pathlib import Path

import pytest

from ppma.api.inbox_delivery import DELIVER, InboxDelivery
from ppma.common.delivery import Withheld
from ppma.runtime.outbound import OutboundDelivery
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.test_inbox import _agent, _feed, _outcomes
from tests.runtime.test_outbound import (
    _DISPATCH,
    _NOW,
    _SPACE,
    _TARGET,
    _Target,
    _Wired,
)
from tests.scenarios.missions_observation import observe

_DRAFT = Withheld(kind="draft", url="https://github.com/owner/repo/pull/9")


def _command() -> dict[str, object]:
    return {
        "target": "inbox",
        "type": DELIVER,
        "args": {"dispatch_id": _DISPATCH, "target": _TARGET, "title": "Fix lock"},
        "about": [],
        "confidence": 0.9,
        "reason": "owner requested publication",
    }


@pytest.mark.anyio
async def test_confirmed_publication_is_exactly_one_draft_matching_its_preview(
    tmp_path: Path,
) -> None:
    agent = _agent(_command)
    wired = _Wired(target=_Target(withheld=_DRAFT))
    await wired.add_dispatch()
    async with v0.v0_backend(tmp_path, agent) as app:
        app.state.inbox.deliveries.outbound = wired.service
        app.state.runtime.outbound = wired.service
        accepted = await helpers.request(
            app,
            "POST",
            "/_local/requests",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=helpers.json_body({"text": f"Publish completed mission {_DISPATCH} as a PR"}),
        )
        assert accepted.status == 202, accepted.body

        async def confirmation() -> object:
            return next((i for i in await _feed(app) if i["kind"] == "confirmation"), None)

        card = await v0.wait_for(confirmation)
        assert wired.target.requests == []
        patch_digest = hashlib.sha256(wired.patch or b"").hexdigest()
        preview_named_patch = "mission.patch" in card["body"] and patch_digest in card["body"]
        assert preview_named_patch, (
            "the preview names the patch, by its digest, that the PR carries"
        )

        endpoint = f"/_local/feed/{card['id']}/confirm"
        answer = helpers.json_body({"action": "allow", "digest": card["digest"]})
        forged = await helpers.request(
            app, "POST", endpoint, headers=helpers.JSON_HEADERS, body=answer
        )
        unauthorized_refused = forged.status in (401, 403)
        stale = await helpers.request(
            app,
            "POST",
            endpoint,
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=helpers.json_body({"action": "allow", "digest": "0" * 64}),
        )
        assert stale.status == 409
        assert not wired.target.requests, "missing credentials or a stale preview published nothing"

        for _ in range(2):
            response = await helpers.request(
                app, "POST", endpoint, headers={**helpers.AUTH, **helpers.JSON_HEADERS}, body=answer
            )
            assert response.status == 200, response.body
        assert len(wired.target.requests) == 1, "the confirmed publication delivered exactly once"
        (sent,) = wired.target.requests
        assert sent.patch == wired.patch, "the created PR carries the previewed patch"
        outcomes = await v0.wait_for(lambda: _outcomes(app))
        assert outcomes[0]["status"] == "executed"
        assert outcomes[0]["path"] == "asked"

        publication = (await wired.service.list(_SPACE))[0]
        notice = next(i for i in await _feed(app) if i["kind"] == "notification")
        notice_named_draft = notice["body"] == _DRAFT.url
        assert notice_named_draft, "the Feed names the one withheld draft to activate"

        promote_path = f"/_local/deliveries/{publication.delivery_id}/promote"
        forged_promote = await helpers.request(
            app, "POST", promote_path, headers=helpers.JSON_HEADERS
        )
        assert forged_promote.status in (401, 403)
        promoted = await helpers.request(
            app, "POST", promote_path, headers={**helpers.AUTH, **helpers.JSON_HEADERS}
        )
        assert promoted.status == 200, promoted.body
        repeat = await helpers.request(
            app, "POST", promote_path, headers={**helpers.AUTH, **helpers.JSON_HEADERS}
        )
        assert repeat.status == 200
        assert len(wired.target.promotions) == 1, "the draft activated exactly once"

        # A restarted runtime service over the same committed stores reads the durable receipt
        # without republishing, and a retry through it adopts the same delivery: no second PR.
        def restarted() -> OutboundDelivery:
            return OutboundDelivery(
                wired.state,
                wired.files,
                wired.committer,
                {"github": wired.target},
                clock=lambda: _NOW,
            )

        fresh_feed = InboxDelivery(restarted(), _SPACE, app.state.inbox._report)
        listed = await fresh_feed.items()
        assert any(item.get("delivery_url") == publication.promotion_url for item in listed), (
            "a restarted Feed still lists the recorded delivery at its activated draft"
        )
        again = await restarted().request(_SPACE, _DISPATCH, _TARGET, title="Retry")
        rediscovered_same_delivery = again.delivery_id == publication.delivery_id
        assert rediscovered_same_delivery
        assert len(wired.target.requests) == 1

        observe(
            preview_named_patch=preview_named_patch,
            target_requests=len(wired.target.requests),
            notice_named_draft=notice_named_draft,
            promotion_requests=len(wired.target.promotions),
            rediscovered_same_delivery=rediscovered_same_delivery,
            unauthorized_refused=unauthorized_refused,
            stale_digest_status=stale.status,
        )
