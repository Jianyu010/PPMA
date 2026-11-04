"""Scenario entrypoint: a confirmed publication is exactly one draft matching its preview (#2051).

Assembled product loop on the fake models: the Feed's confirmation previews the mission.patch the
PR will carry; the owner's allow delivers exactly once and the target withholds one draft, which
the Feed then names for activation; an unauthenticated confirm or promote, or a stale digest,
never publishes; a restart discovers the recorded delivery instead of creating a second PR.
"""

from pathlib import Path

import pytest

from ppma.api.inbox_delivery import DELIVER, InboxDelivery
from ppma.common.delivery import Withheld
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.test_inbox import _agent, _feed, _outcomes
from tests.runtime.test_outbound import _DISPATCH, _SPACE, _TARGET, _Target, _Wired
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
        assert "mission.patch" in card["body"], "the preview names the patch the PR will carry"

        endpoint = f"/_local/feed/{card['id']}/confirm"
        answer = helpers.json_body({"action": "allow", "digest": card["digest"]})
        forged = await helpers.request(
            app, "POST", endpoint, headers=helpers.JSON_HEADERS, body=answer
        )
        assert forged.status in (401, 403)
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
        assert notice["body"] == _DRAFT.url, "the Feed names the one withheld draft to activate"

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

        # A restart reads the durable receipt without republishing, and a retry through the
        # runtime service adopts the same delivery instead of creating a second PR.
        fresh = InboxDelivery(wired.service, _SPACE, app.state.inbox._report)
        assert any(
            i.get("delivery_url") == publication.promotion_url for i in await fresh.items()
        ), "a restarted Feed still lists the recorded delivery at its activated draft"
        again = await wired.service.request(_SPACE, _DISPATCH, _TARGET, title="Retry")
        assert again.delivery_id == publication.delivery_id
        assert len(wired.target.requests) == 1

        observe(
            preview_named_patch=True,
            target_requests=len(wired.target.requests),
            notice_named_draft=True,
            promotion_requests=len(wired.target.promotions),
            rediscovered_same_delivery=again.delivery_id == publication.delivery_id,
            unauthorized_status=forged.status,
            stale_digest_status=stale.status,
        )
