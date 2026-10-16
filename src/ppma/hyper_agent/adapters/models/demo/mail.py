"""Mail interpretation and replanning fixtures over actual calendar facts and user answers."""

import json
import re
from datetime import datetime, timedelta
from typing import Any

from ppma.hyper_agent.adapters.models.demo.attention import Emitter, Events, Results
from ppma.hyper_agent.adapters.models.demo.copy import slot
from ppma.hyper_agent.adapters.models.demo.tennis import partners


def mail_actions(
    context: dict[str, Any],
    emit: Emitter,
    events: Events,
    result: Results,
    issued: list[dict[str, Any]],
) -> dict[str, Any] | None:
    now = datetime.fromisoformat(context["clock"])
    monday = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    blocks: dict[str, dict[str, Any]] = {}
    for type_ in ["calendar.event_added", "calendar.event_updated"]:
        for event in events(type_):
            blocks[event["payload"]["event_id"]] = event["payload"]
    every = dict(blocks)  # removed blocks too: what a meeting displaced
    for event in events("calendar.event_removed"):
        blocks.pop(event["payload"]["event_id"], None)
    preference = any(
        item["category"] == "preference"
        and item["pinned"]
        and item["claim"]["data"].get("dimension") == "meetings_outrank_workouts"
        for item in context["memory"]
    )
    tennis_sources = [
        item["item_id"]
        for item in context["memory"]
        if (
            item["category"] == "preference"
            and item["pinned"]
            and item["claim"]["data"].get("dimension") == "meetings_outrank_workouts"
        )
        or (item["category"] == "pattern" and item["claim"]["data"].get("behaviour") == "tennis")
        or (
            item["category"] == "relation"
            and item["claim"]["data"].get("relation") == "tennis partner"
        )
    ]
    meetings = []
    for event in events("mail.received"):
        payload = event["payload"]
        invite = payload.get("invite")
        if not invite:
            # The fixture supports explicit weekday/time confirmations, rather than guessing dates.
            match = re.search(
                r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+(\d{1,2}):(\d{2})", payload.get("body", "")
            )
            if match and "confirmed" in payload.get("body", "").lower():
                day = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].index(match[1])
                received = datetime.fromisoformat(event["occurred_at"])
                start = (received + timedelta(days=(day - received.weekday()) % 7)).replace(
                    hour=int(match[2]), minute=int(match[3]), second=0, microsecond=0
                )
                invite = {
                    "title": payload["subject"],
                    "start": start.isoformat(),
                    "end": (start + timedelta(hours=2)).isoformat(),
                }
        if invite and "tennis" not in payload.get("subject", "").lower():
            meetings.append(invite)
            emit(
                "meeting:" + event["event_id"],
                "calendar",
                "calendar.add_block",
                {
                    "title": invite["title"],
                    "start": invite["start"],
                    "end": invite["end"],
                    "owner": "ppma",
                    "status": "confirmed",
                    "reminders": [],
                    "tags": [],
                },
                "The mail app's invite or an explicit confirmation describes this meeting",
            )
            if preference:
                for block in blocks.values():
                    if block["owner"] != "ppma" or block["title"] != "Recovery run":
                        continue
                    if datetime.fromisoformat(block["start"]) < datetime.fromisoformat(
                        invite["end"]
                    ) and datetime.fromisoformat(invite["start"]) < datetime.fromisoformat(
                        block["end"]
                    ):
                        emit(
                            "move:" + block["event_id"],
                            "calendar",
                            "calendar.delete_block",
                            {
                                "event_id": block["event_id"],
                            },
                            "The user's pinned rule prioritizes meetings over PPMA suggestions",
                        )
    weekend = monday + timedelta(days=5)

    def this_week(value: str | None) -> bool:
        return value is not None and monday <= datetime.fromisoformat(value) < weekend + timedelta(
            2
        )

    # Only this week's runs displaced by this week's meetings make the evenings "fill up".
    displaced = [
        command
        for command in issued
        if str(command.get("effect_key", "")).startswith("move:")
        and this_week(every.get(command["effect_key"].removeprefix("move:"), {}).get("start"))
    ]
    if displaced and sum(this_week(meeting["start"]) for meeting in meetings) >= 2:
        key = "tennis-slots:" + weekend.date().isoformat()
        emit(
            key,
            "calendar",
            "calendar.find_free_slots",
            {
                "from": weekend.isoformat(),
                "to": (weekend + timedelta(days=2)).isoformat(),
                "min_minutes": 180,
            },
            "Query the calendar after conflicting recovery runs are removed",
        )
        availability = result("calendar.find_free_slots", key)
        if availability:
            options = []
            starts: list[datetime] = []
            for slot in availability.get("slots", []):
                start = datetime.fromisoformat(slot["start"])
                boundary = datetime.fromisoformat(slot["end"])
                for offset in range((boundary.date() - start.date()).days + 1):
                    date = start + timedelta(days=offset)
                    if date.weekday() not in {5, 6}:
                        continue
                    preferred = date.replace(
                        hour=14 if date.weekday() == 5 else 15, minute=0, second=0, microsecond=0
                    )
                    end = preferred + timedelta(hours=3)
                    if preferred < start or end > boundary:
                        continue
                    # Delayed processing: a slot already under way can no longer be offered,
                    # and offering it would make the ask expire on arrival.
                    if preferred <= now:
                        continue
                    label = preferred.strftime("%a %H:%M")
                    if label in options:
                        continue
                    options.append(label)
                    starts.append(preferred)
                    emit(
                        "tennis:" + preferred.date().isoformat(),
                        "calendar",
                        "calendar.add_block",
                        {
                            "title": "Tennis singles",
                            "start": preferred.isoformat(),
                            "end": end.isoformat(),
                            "status": "tentative",
                            "owner": "ppma",
                            "reminders": [(preferred - timedelta(minutes=30)).isoformat()],
                            "tags": [],
                        },
                        "The calendar has a free weekend slot for reversible tennis suggestions",
                        sources=tennis_sources,
                    )
            if options:
                # The 3 h block is two 90-minute singles: suggest one partner per match.
                suggested = [name for name, _ in partners(events, now)][:2]
                emit(
                    "tennis-ask:" + weekend.date().isoformat(),
                    "megaentrance",
                    "ui.ask",
                    {
                        "question": (
                            "Evenings are filling up. Swap the lost runs for 3 h of tennis "
                            "singles? Pick a slot and who to invite. Suggested: "
                        )
                        + ", ".join(suggested),
                        "options": options,
                        "allow_free_text": True,
                    },
                    "Ask before inviting anyone or confirming a commitment",
                    # Open until the earliest offered slot starts, never past it; every
                    # offered slot is still in the future, so the ask never arrives expired.
                    expires=min(starts),
                    sources=tennis_sources,
                )
    from ppma.hyper_agent.adapters.models.demo.replies import reply_actions

    reply_actions(context, emit, events)
    return invitation_dispatch(context, events, issued, blocks)


def invitation_dispatch(
    context: dict[str, Any],
    events: Events,
    issued: list[dict[str, Any]],
    blocks: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    asks = {
        command["command_id"]: command
        for command in issued
        if command["type"] == "ui.ask"
        and str(command.get("effect_key", "")).startswith(("tennis-ask:", "reply:"))
    }
    dispatched = {
        record["value"].get("effect_key")
        for record in context["state_records"]
        if record["key"].startswith("dispatches/")
    }
    addresses = {}
    for event in events("mail.sent"):
        to = event["payload"].get("to", [])
        for address in [to] if isinstance(to, str) else to:
            addresses[address.split("@")[0].lower()] = address
    for event in events("command.outcome"):
        payload = event["payload"]
        ask = asks.get(event.get("causation_id"))
        if ask is None or payload.get("status") != "executed" or payload.get("path") != "asked":
            continue
        key = "invite:" + event["event_id"]
        if key in dispatched:
            continue
        answer = (payload.get("result") or {}).get("answer", "")
        contacts = [
            address
            for name, address in addresses.items()
            if re.search(r"\b" + re.escape(name) + r"\b", answer, flags=re.IGNORECASE)
        ]
        contacts.sort(key=lambda address: answer.lower().index(address.split("@")[0].lower()))
        if not contacts:
            continue
        candidates = sorted(
            (
                block
                for block in blocks.values()
                if block["owner"] == "ppma" and block["title"] == "Tennis singles"
            ),
            key=lambda block: datetime.fromisoformat(block["start"]),
        )
        _, marker, half = str(ask.get("effect_key", "")).partition(":replace:")
        replacement = bool(marker)
        if replacement:
            start, end = half.split("/")
            candidates = [{"start": start, "end": end}]
        elif "sat" in answer.lower():
            candidates = [
                block
                for block in candidates
                if datetime.fromisoformat(block["start"]).weekday() == 5
            ]
        elif "sun" in answer.lower():
            candidates = [
                block
                for block in candidates
                if datetime.fromisoformat(block["start"]).weekday() == 6
            ]
        else:
            # The index names one of the ask's offered labels, not a position in report order.
            index = (payload.get("result") or {}).get("option_index")
            offered = ask["args"].get("options") or []
            if index is None or not 0 <= index < len(offered):
                continue
            candidates = [
                block
                for block in candidates
                if datetime.fromisoformat(block["start"]).strftime("%a %H:%M") == offered[index]
            ]
        if len(candidates) != 1:
            continue
        selected = candidates[0]
        day = datetime.fromisoformat(selected["start"])
        finish = datetime.fromisoformat(selected["end"])
        label = slot(day, finish)
        # The 3 h block is two 90-minute singles: each invitee names their own match, first
        # named at the earlier half (plan §6). A replacement invite is one half already.
        midpoint = day + (finish - day) / 2
        matches = []
        for index in range(len(contacts)):
            if len(contacts) == 1:
                match_start, match_end = day, finish
            else:
                match_start, match_end = (day, midpoint) if index == 0 else (midpoint, finish)
            matches.append(
                {
                    "start": match_start.isoformat(),
                    "end": match_end.isoformat(),
                    "label": slot(match_start, match_end),
                }
            )
        # One thread per invitation; a replacement invite starts its own.
        thread = f"tennis-{day:%a}".lower()
        if replacement:
            thread += "-" + "-".join(address.split("@")[0].lower() for address in contacts)
        scope: dict[str, Any] = {
            "recipients": contacts,
            "slot": {"start": selected["start"], "end": selected["end"]},
            "subject": "Tennis " + day.strftime("%A"),
            "thread_id": thread,
            "label": label,
            "matches": matches,
            "tone": [event["payload"]["body"] for event in events("mail.sent")][-3:],
        }
        scope["max_commands"] = len(contacts)
        scope["unique_paths"] = ["commands.*.args.to"]
        # Each recipient must name their own match: the correlated rule pairs a command's
        # ``args.to`` with the one label its invitee was assigned, so a swapped or omitted time
        # fails the scope gate even if the decider would approve it.
        labels_by_recipient = {
            address: [matches[index]["label"]] for index, address in enumerate(contacts)
        }
        scope["rules"] = [
            {"path": "commands.*.target", "equals": "mail"},
            {"path": "commands.*.type", "equals": "mail.send"},
            {"path": "commands.*.args.to", "one_of": contacts},
            {"path": "commands.*.slot", "equals": scope["slot"]},
            {"path": "commands.*.args.subject", "equals": scope["subject"]},
            {"path": "commands.*.args.thread_id", "equals": thread},
            {
                "path": "commands.*",
                "by": "args.to",
                "text": "args.body",
                "contains": labels_by_recipient,
            },
        ]
        return {
            "title": "Draft tennis invitations",
            "goal": "Draft invites to the explicitly named contacts for the selected slot",
            "completion_criteria": [
                "Recipients and slot exactly match the authorized scope",
                "Draft only; the mail app requires confirmation",
            ],
            "context": [{"ref": "authorized_scope", "content": json.dumps(scope)}],
            "tool_scope": ["mail.send"],
            "stop_conditions": ["Never send mail", "No other recipients or slots"],
            "return_to": "megaentrance",
            "effect_key": key,
        }
    return None
