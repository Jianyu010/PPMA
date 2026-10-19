"""Attention metrics from durable records (#181), never from the process-local tap.

Days are UTC issuance/recording cohorts, including days with no activity. Outcomes are
observed through a fixed ledger head, so unanswered commands are censored, not failures.
An executed/rejected/modified outcome is only a proxy for correctness, not a user rating.
Tool effects use the current manifest snapshot; unknown tools are reported separately.

The scan costs O(entries in the space), never O(``days``): an outcome inside the window may answer
a command issued long before it, so every command must be seen for late answers to be censored
correctly. ``days`` bounds the reported window and ``PAGE_SIZE`` the memory of one read, not the
total work.
"""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.core.records import SYSTEM_SPACE
from ppma.storage.ports.read import EventLedgerReader, LedgerEntry, StateReader, StateRecord
from ppma_contracts.envelope import Kind, Message

PAGE_SIZE = 500


def _day(at: datetime) -> str:
    return at.astimezone(UTC).date().isoformat()


def _effects(records: Sequence[StateRecord]) -> dict[tuple[str, str], str]:
    """``(app, tool) -> effect`` from the current manifests (``apps/<app>/manifest``).

    A record value is opaque state, so every field is read defensively: one malformed manifest
    record (older, partial, or written by something other than a manifest) is skipped rather than
    raising through the whole snapshot. Its tools then fall into ``unknown_tools``, the same
    bucket as tools no readable manifest declares.
    """
    effects: dict[tuple[str, str], str] = {}
    for record in records:
        if not record.key.endswith("/manifest"):
            continue
        app, tools = record.value.get("app"), record.value.get("tools")
        if not isinstance(app, str) or not isinstance(tools, list):
            continue
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            name, effect = tool.get("name"), tool.get("effect")
            if isinstance(name, str) and isinstance(effect, str):
                effects[(app, name)] = effect
    return effects


def _empty() -> dict[str, Any]:
    return {
        "explicit_inputs": 0,
        "actions_issued": 0,
        "actions_executed": 0,
        "actions_auto": 0,
        "actions_asked": 0,
        "unknown_tools": 0,
        "questions": 0,
        "questions_dismissed": 0,
        "questions_unanswered_expired": 0,
        "calibration_samples": 0,
        "squared_error": 0.0,
        "bins": [{"count": 0, "confidence_sum": 0.0, "executed": 0} for _ in range(10)],
    }


def _finish(counts: dict[str, Any]) -> dict[str, Any]:
    result = {key: value for key, value in counts.items() if key not in {"bins", "squared_error"}}
    n = counts["actions_executed"]
    result["autonomous_share"] = counts["actions_auto"] / n if n else None
    n = counts["calibration_samples"]
    result["outcome_proxy_brier"] = counts["squared_error"] / n if n else None
    result["reliability"] = [
        {
            "lower": i / 10,
            "upper": (i + 1) / 10,
            "count": bucket["count"],
            "mean_confidence": bucket["confidence_sum"] / bucket["count"],
            "executed_share": bucket["executed"] / bucket["count"],
        }
        for i, bucket in enumerate(counts["bins"])
        if bucket["count"]
    ]
    return result


class AttentionMetrics:
    """Read-only, restart-independent cohorts.

    The whole ledger is scanned in bounded pages through a captured head, because a windowed
    outcome may answer a command issued before the window; ``days`` sizes the report, not the
    scan. Manifests are read once, separately: this is explicitly a current-tool classification,
    not a historical manifest reconstruction. Memory holds window commands plus ids/targets of
    historical commands awaiting their first outcome. No payload text or command ids leave the
    report.
    """

    def __init__(
        self,
        ledger: EventLedgerReader,
        state: StateReader,
        *,
        clock: Callable[[], datetime],
    ) -> None:
        self._ledger, self._state, self._clock = ledger, state, clock

    async def snapshot(self, space: str, *, days: int = 7) -> dict[str, Any]:
        """Last ``days`` UTC calendar days through now (today is partial), at most 366."""
        if not 1 <= days <= 366:
            raise ValueError("days must be in [1, 366]")
        now = self._clock().astimezone(UTC)
        start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
        daily = {_day(start + timedelta(days=i)): _empty() for i in range(days)}
        effects = _effects(await self._state.list(SYSTEM_SPACE, prefix="apps/"))
        head = await self._ledger.head(space)
        commands: dict[str, LedgerEntry] = {}
        outcomes: dict[str, Message] = {}
        awaiting: dict[str, str | None] = {}
        cursor = 0
        truncated = False
        while cursor < head:
            page = await self._ledger.read(space, after=cursor, limit=PAGE_SIZE)
            if not page:
                # A conforming ledger is gapless up to its head, so an empty page here means
                # entries it counted are unreadable now (retention) or head and read disagree.
                # Report the entries that were readable, flagged, not a failed endpoint.
                truncated = True
                break
            advanced = False
            for entry in page:
                if entry.seq > head:
                    break
                advanced = True
                cursor = entry.seq
                if entry.recorded_at > now:
                    continue
                in_window = entry.recorded_at >= start
                message = entry.message
                if message.kind is Kind.COMMAND and message.source.app == "ppma":
                    awaiting[message.id] = message.target
                    if in_window:
                        commands[message.id] = entry
                elif message.kind is Kind.EVENT:
                    if in_window and (
                        message.type in {"user.request", "user.correction"}
                        or (
                            message.type == "converse.turn"
                            and message.payload.get("role") == "user"
                        )
                    ):
                        daily[_day(entry.recorded_at)]["explicit_inputs"] += 1
                    cause = message.causation_id or ""
                    if (
                        message.type == "command.outcome"
                        and cause in awaiting
                        and message.source.app == awaiting[cause]
                    ):
                        del awaiting[cause]
                        if in_window and cause in commands:
                            outcomes[cause] = message
                        if (
                            in_window
                            and message.payload.get("path") == "asked"
                            and message.payload.get("status")
                            in {"executed", "rejected", "modified", "dismissed"}
                        ):
                            daily[_day(entry.recorded_at)]["explicit_inputs"] += 1
            if not advanced:
                # The page held only entries past the captured head, so ``cursor`` did not
                # move and this page would be read again forever: head and read disagree.
                truncated = True
                break
        for command_id, entry in commands.items():
            message = entry.message
            counts = daily[_day(entry.recorded_at)]
            outcome = outcomes.get(command_id)
            status = outcome.payload.get("status") if outcome else None
            path = outcome.payload.get("path") if outcome else None
            if message.type == "ui.ask":
                counts["questions"] += 1
                counts["questions_dismissed"] += status == "dismissed"
                counts["questions_unanswered_expired"] += status == "expired" or (
                    outcome is None and message.expires_at is not None and message.expires_at <= now
                )
                continue
            if message.type.startswith("ui.") or message.type in {
                "resources.read",
                "policy.set_threshold",
            }:
                continue
            effect = effects.get((message.target or "", message.type))
            if effect is None:
                counts["unknown_tools"] += 1
                continue
            if effect == "none":
                continue
            counts["actions_issued"] += 1
            if status == "executed" and path in {"auto", "asked"}:
                counts["actions_executed"] += 1
                counts[f"actions_{path}"] += 1
            if status in {"executed", "rejected", "modified"} and message.confidence is not None:
                confidence = message.confidence
                label = int(status == "executed")
                counts["calibration_samples"] += 1
                counts["squared_error"] += (confidence - label) ** 2
                bucket = counts["bins"][min(int(confidence * 10), 9)]
                bucket["count"] += 1
                bucket["confidence_sum"] += confidence
                bucket["executed"] += label
        total = _empty()
        for counts in daily.values():
            for key in total:
                if key != "bins":
                    total[key] += counts[key]
            for target, source in zip(total["bins"], counts["bins"], strict=True):
                for key in target:
                    target[key] += source[key]
        return {
            "space": space,
            "head": head,
            "truncated": truncated,
            "from": start.isoformat(),
            "as_of": now.isoformat(),
            "timezone": "UTC",
            "tool_classification": "current_manifest",
            "outcome_selection": "first_matching_target_outcome_through_head",
            "limitations": [
                "Executed/rejected/modified are correctness proxies, not user ratings.",
                "Expired unanswered questions are a proxy; delivery and intent are unknown.",
                "Inputs count requests, corrections, user turns and matched human outcomes.",
                "Effects use current manifests; changes and unknown tools limit coverage.",
            ],
            "totals": _finish(total),
            "daily": [{"date": day, **_finish(counts)} for day, counts in daily.items()],
        }
