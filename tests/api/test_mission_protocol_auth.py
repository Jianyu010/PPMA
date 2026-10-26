"""An authenticated App's facts cannot impersonate the in-process Missions peer (#1477 B3)."""

from pathlib import Path

import pytest

from ppma.api.auth import StrictAuth
from ppma.common.mission_protocol import ControlResultPayload, ControlResultValue
from ppma.core.facade.mission_messages import sender_key
from ppma.core.mission_control import keys
from ppma.core.mission_control.plan import MissionCommit
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from tests.api import helpers
from tests.core.facade.test_mission_messages import (
    AT,
    ATTEMPT_ID,
    CONTROL_MESSAGE_ID,
    SPACE,
    TASK_ID,
    Harness,
    _control,
    _message,
)


@pytest.mark.anyio
@pytest.mark.parametrize("forged_task", [False, True])
async def test_app_token_cannot_submit_internal_control_result(
    tmp_path: Path,
    forged_task: bool,
) -> None:
    built = helpers.build_app(tmp_path, auth=StrictAuth("owner-token-for-protocol-auth-regression"))
    fixture = Harness()
    await built.runtime.start()
    try:
        await built.core.register_manifest(helpers.manifest("notes"))
        token = await built.core.issue_app_token("notes", revoke_previous=False)
        task, attempt = await fixture.task(), await fixture.attempt()
        control = _control(target_attempts=(ATTEMPT_ID,))
        await built.core._committer.commit_mission(
            SPACE,
            MissionCommit(records=(task, attempt, control)),
            trigger="test.seed",
        )
        before = {
            record.key: record.value for record in await built.state.list(SPACE, prefix="mission_")
        }
        envelope = _message(
            ControlResultPayload(
                control_message_id=CONTROL_MESSAGE_ID,
                result=ControlResultValue.STOPPED,
            ),
            task_id=new_ulid() if forged_task else TASK_ID,
        )
        app_event = Message(
            id=envelope.message_id,
            space=SPACE,
            kind=Kind.EVENT,
            type=envelope.type,
            source=Source(app="notes", app_version="1"),
            occurred_at=AT,
            payload=envelope.model_dump(mode="json"),
        )
        response = await helpers.request(
            built.app,
            "POST",
            f"/v0/spaces/{SPACE}/messages",
            headers={"Authorization": f"Bearer {token.token}", **helpers.JSON_HEADERS},
            body=MessageBatch(messages=[app_event]).model_dump_json().encode(),
        )
        assert response.status == 202, response.body
        assert await built.runtime.settle(5)
        assert await built.ledger.get(SPACE, app_event.id) is not None
        after = {
            record.key: record.value for record in await built.state.list(SPACE, prefix="mission_")
        }
        assert after == before, "app data must never confirm a stop or mutate mission records"
        assert (
            await built.state.get(
                SPACE, keys.receipt_key(sender_key(envelope.task_id), envelope.message_id)
            )
            is None
        )
        from tests.scenarios.missions_observation import observe

        observe(mission_state_unchanged=after == before, internal_receipt_absent=True)
    finally:
        await built.runtime.stop()
