"""Wire ADR-0045 learning into the ordinary version-checked intake commit.

Policy changes use the existing SDK command and actionable inbox questions. A notice
is issued only after the app confirms application. Undo checks the current row, so an
old question cannot overwrite a newer policy or a pin. No model interprets these actions.
"""

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from ppma.core import policy_learning as learner
from ppma.core.commander.tools import load_manifests
from ppma.core.commander.work import WorkRecord
from ppma.core.commit import command_id
from ppma.core.decisions import ActivationDecision, BasisRef, CommandDraft, Delta
from ppma.core.facade.commits import Commit, decision
from ppma.core.records import INBOX_APP, policy_key
from ppma_contracts.envelope import Message
from ppma_contracts.manifest import PolicyEntry, PolicyOrigin
from ppma_contracts.standard import (
    COMMAND_OUTCOME,
    POLICY_CHANGED,
    POLICY_SET_THRESHOLD,
    UI_ASK,
    USER_CORRECTION,
    PolicyChangedPayload,
)


def is_signal(message: Message) -> bool:
    """An explicit app undo, or an edit explicitly naming the corrected command.

    Ordinary change events caused by executing a command are not corrections.
    User corrections use their causation_id; apps may emit *.reverted / *.undone,
    or explicitly carry corrects_command_id equal to that causal command id.
    """
    return message.type == POLICY_CHANGED or bool(
        message.causation_id
        and (
            message.type.endswith((".reverted", ".undone"))
            or message.payload.get("corrects_command_id") == message.causation_id
        )
    )


async def enrich(
    commit: Commit, space: str, message: Message, built: ActivationDecision
) -> ActivationDecision:
    """Re-read at each optimistic rebuild; commands, evidence and dedupe share one commit."""
    if message.type not in (POLICY_CHANGED, COMMAND_OUTCOME, USER_CORRECTION) and not is_signal(
        message
    ):
        return built
    if message.type != POLICY_CHANGED and not message.causation_id:
        return built
    state, now = commit.state, commit.clock()
    processed = f"{learner.PREFIX}events/{message.id}"
    if await state.get(space, processed) is not None:
        return built
    deltas: list[Delta] = []
    drafts: list[CommandDraft] = []
    value = message.payload
    cid = message.causation_id or ""
    issued = await state.get(space, f"commands/{cid}") if cid else None
    command = issued.value if issued else {}
    request = await state.get(space, f"{learner.PREFIX}requests/{cid}") if cid else None
    notice = await state.get(space, f"{learner.PREFIX}notices/{cid}") if cid else None
    update: learner.Update | None = None
    make_notice: dict[str, Any] | None = None
    if message.type == POLICY_CHANGED:
        try:
            changed = PolicyChangedPayload.model_validate(value, strict=True)
        except ValidationError:
            return built
        app, tool = message.source.app, changed.tool
        manifests = await load_manifests(state)
        if any(t.name == tool for m in manifests.values() if m.app == app for t in m.tools):
            deltas.append(
                Delta(
                    policy_key(app, tool),
                    {
                        **changed.model_dump(mode="json"),
                        "origin": "user" if changed.pinned else "learned",
                        "revision": message.id,
                    },
                )
            )
    elif message.type == COMMAND_OUTCOME and command.get("target") == message.source.app:
        if request is not None and not request.value.get("done"):
            data = dict(request.value)
            app, tool = data["app"], data["after"]["tool"]
            mirror = await state.get(space, policy_key(app, tool))
            if value.get("status") == "executed":
                if mirror and mirror.value.get("request_id") == cid:
                    deltas.append(Delta(mirror.key, {**data["after"], "revision": cid}))
                    make_notice = data if data.get("notify", True) else None
            elif mirror and mirror.value.get("request_id") == cid:
                # A pin or another user edit clears request_id and therefore wins.
                deltas.append(Delta(mirror.key, data["before"]))
            deltas.append(Delta(request.key, {**data, "done": True}))
        elif notice is not None and not notice.value.get("answered"):
            data = dict(notice.value)
            result = value.get("result") or {}
            choice = result.get("option_index")
            if (
                value.get("status") == "executed"
                and value.get("path") == "asked"
                and choice in (0, 1)
            ):
                mirror = await state.get(space, policy_key(data["app"], data["after"]["tool"]))
                if (
                    mirror
                    and not mirror.value.get("pinned")
                    and mirror.value.get("revision") == data.get("revision")
                    and all(
                        mirror.value.get(k) == data["after"][k] for k in ("threshold", "always_ask")
                    )
                ):
                    old_policy = PolicyEntry.model_validate(mirror.value)
                    new_policy = (
                        PolicyEntry.model_validate(data["before"])
                        if choice == 0
                        else old_policy.model_copy(update={"always_ask": True})
                    )
                    update = learner.Update(
                        data["app"],
                        old_policy,
                        new_policy,
                        "the owner chose " + learner.OPTIONS[choice],
                    )
            deltas.append(Delta(notice.key, {**data, "answered": True}))
        else:
            update, learned = await _judgement(commit, space, message, command, wrong=False)
            deltas.extend(learned)
    elif message.type == USER_CORRECTION or is_signal(message):
        if command and (
            message.type == USER_CORRECTION or command.get("target") == message.source.app
        ):
            update, learned = await _judgement(commit, space, message, command, wrong=True)
            deltas.extend(learned)
    if not deltas and update is None and make_notice is None:
        return built
    deltas.append(Delta(processed, {"event_id": message.id}))
    if update is not None:
        manifests = await load_manifests(state)
        manifest = manifests.get(update.app)
        label = update.after.tool
        if manifest is not None:
            declaration = next((t for t in manifest.tools if t.name == update.after.tool), None)
            if declaration is not None:
                label = f"{manifest.display_name}: {declaration.description}"
        cid_new = command_id(built.decision_id, len(built.commands))
        before = update.before.model_dump(mode="json")
        after = update.after.model_copy(update={"origin": PolicyOrigin.LEARNED}).model_dump(
            mode="json"
        )
        drafts.append(
            CommandDraft(
                update.app,
                POLICY_SET_THRESHOLD,
                {
                    "tool": update.after.tool,
                    "threshold": update.after.threshold,
                    "always_ask": update.after.always_ask,
                },
                1.0,
                True,
                update.reason,
                origin="policy",
            )
        )
        deltas.extend(
            (
                Delta(
                    policy_key(update.app, update.after.tool),
                    {**after, "request_id": cid_new, "revision": cid_new},
                ),
                Delta(
                    f"{learner.PREFIX}requests/{cid_new}",
                    {
                        "app": update.app,
                        "before": before,
                        "after": after,
                        "reason": update.reason,
                        "revision": cid_new,
                        "label": label,
                        "notify": notice is None,
                    },
                ),
            )
        )
    if make_notice is not None and space == "me":
        cid_new = command_id(built.decision_id, len(built.commands) + len(drafts))
        after = make_notice["after"]
        mode = (
            "ask every time"
            if after["always_ask"]
            else f"ask below {after['threshold']:.0%} confidence"
        )
        drafts.append(
            CommandDraft(
                INBOX_APP,
                UI_ASK,
                {
                    "question": (
                        f"For {make_notice['label']}, PPMA will {mode}. "
                        f"Reason: {make_notice['reason']}. Keep this change?"
                    ),
                    "options": list(learner.OPTIONS),
                    "allow_free_text": False,
                },
                1.0,
                True,
                "tell the owner a learned execution-policy change",
                origin="policy",
            )
        )
        deltas.append(Delta(f"{learner.PREFIX}notices/{cid_new}", make_notice))
    issued_drafts = commit.issue(drafts).commands
    for index, draft in enumerate(issued_drafts, start=len(built.commands)):
        cid_new = command_id(built.decision_id, index)
        work = WorkRecord(
            kind="command",
            id=cid_new,
            target=draft.target,
            type=draft.type,
            issued_at=now,
            decision_id=built.decision_id,
            expires_at=draft.expires_at,
            question=str(draft.args.get("question", "")),
            options=tuple(draft.args.get("options", ())),
        )
        deltas.append(commit.work_delta(work))
        if draft.expires_at is not None:
            deltas.append(commit.expiry_timer(cid_new, draft.expires_at))
    return decision(
        built.decision_id,
        rationale=built.rationale,
        basis=(*built.basis, BasisRef("policy_learning", message.id)),
        deltas=(*built.deltas, *deltas),
        commands=(*built.commands, *issued_drafts),
        dispatch=built.dispatch,
        reply=built.reply,
        expected_version=built.expected_version,
    )


async def _judgement(
    commit: Commit, space: str, message: Message, command: Mapping[str, Any], *, wrong: bool
) -> tuple[learner.Update | None, tuple[Delta, ...]]:
    cid = message.causation_id or ""
    app, name = command.get("target"), command.get("type")
    if not app or not name:
        return None, ()
    label = await commit.state.get(space, f"calibration/labels/{cid}") if wrong else None
    payload = label.value if label else message.payload
    if wrong and (label is None or payload.get("status") != "executed"):
        return None, ()
    manifests = await load_manifests(commit.state)
    tool = next(
        (t for m in manifests.values() if m.app == app for t in m.tools if t.name == name), None
    )
    if tool is None:
        return None, ()
    learned = await learner.learn(
        commit.state,
        space,
        app=app,
        tool=tool,
        command_id=cid,
        path=str(payload.get("path", "")),
        status=str(payload.get("status", "")),
        wrong_auto=wrong,
        now=commit.clock(),
        issued_at=str(command.get("issued_at", "")),
    )
    return learned.update, learned.deltas
