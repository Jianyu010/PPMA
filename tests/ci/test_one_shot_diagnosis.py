"""No-write, no-note-text incident correlation for issue #1851."""

import json
import sqlite3
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ppma.core.commander.receipts import Receipt, receipt_key
from scripts.diagnose_one_shot import diagnose


class DuplicateObsidianDiagnosisTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "ppma.sqlite"
        with sqlite3.connect(self.path) as connection:
            connection.executescript(
                "CREATE TABLE state (space TEXT, key TEXT, value_json TEXT, version INTEGER, "
                "updated_at TEXT, provenance_json TEXT);"
                "CREATE TABLE events (space TEXT, seq INTEGER, message_id TEXT, "
                "message_json TEXT, recorded_at TEXT);"
            )

    def state(self, key: str, value: dict[str, Any]) -> None:
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "INSERT INTO state VALUES (?, ?, ?, ?, ?, ?)",
                ("me", key, json.dumps(value), 1, "2026-10-28T08:00:00+00:00", "{}"),
            )

    def event(self, seq: int, kind: str, day: int, *, cause: str | None = None) -> None:
        value = {
            "id": f"evt{seq}",
            "type": kind,
            "occurred_at": f"2026-10-{day:02d}T08:10:00+00:00",
            "causation_id": cause,
            "payload": {
                "status": "executed",
                "result": {"verified_on_disk": True},
                "secret": "PRIVATE_NOTE_TEXT",
            },
        }
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?)",
                ("me", seq, value["id"], json.dumps(value), value["occurred_at"]),
            )

    def command(
        self,
        ident: str,
        day: int,
        *,
        operation: str = "obsidian.update_note",
        issued_at: str | None = None,
    ) -> None:
        self.state(
            f"commands/{ident}",
            {
                "command_id": ident,
                "decision_id": f"d{ident}",
                "type": operation,
                "target": "obsidian" if operation.startswith("obsidian") else "inbox",
                "issued_at": issued_at or f"2026-10-{day:02d}T08:00:00+00:00",
                "args": {
                    "note_id": "PRIVATE_NOTE_IDENTIFIER",
                    "content": "PRIVATE_NOTE_TEXT",
                    "title": "PRIVATE_TITLE",
                    "body": "PRIVATE_NOTE_TEXT",
                },
            },
        )
        self.state(
            f"surface/work/{ident}",
            {"status": "settled", "event_ids": [f"user-on-{day}"], "id": ident},
        )

    def receipt(self, event_id: str, digest: str, command_id: str) -> None:
        """One receipt in the exact stored shape produced by commander/receipts.deltas()."""
        receipt = Receipt(
            event_id=event_id,
            target="obsidian",
            type="obsidian.update_note",
            digest=digest,
            command_id=command_id,
            decision_id=f"d{command_id}",
            at=datetime.fromisoformat("2026-10-27T08:00:00+00:00"),
        )
        self.state(receipt_key(event_id, digest), receipt.model_dump(mode="json"))

    def report(self) -> dict[str, Any]:
        return diagnose(self.path, start=date(2026, 10, 27), days=2)

    def test_distinct_cross_day_write_commands_are_visible_without_note_text(
        self,
    ) -> None:
        self.command("first", 27)
        self.command("second", 28)
        self.command("notice", 28, operation="ui.notify")
        self.event(1, "user.request", 27)
        self.event(2, "command.outcome", 27, cause="first")
        self.event(3, "command.outcome", 28, cause="second")
        report = self.report()
        assert [x["command_id"] for x in report["obsidian_writes"]] == [
            "first",
            "second",
        ]
        assert report["counts_per_day"]["writes"] == {"2026-10-27": 1, "2026-10-28": 1}
        assert report["obsidian_writes"][0]["outcomes"][0]["status"] == "executed"
        assert report["obsidian_writes"][1]["outcomes"][0]["verified_on_disk"]
        assert "multiple_write_commands" in report["signals_not_verdicts"][0]
        assert len(report["notifications"]) == 1
        serialized = json.dumps(report)
        for private in (
            "PRIVATE_NOTE_TEXT",
            "PRIVATE_TITLE",
            "PRIVATE_NOTE_IDENTIFIER",
        ):
            assert private not in serialized

    def test_same_command_redelivery_distinct_from_new_command(self) -> None:
        self.command("first", 27)
        self.event(1, "command.outcome", 27, cause="first")
        self.event(2, "command.outcome", 28, cause="first")
        report = self.report()
        assert len(report["obsidian_writes"]) == 1
        assert len(report["obsidian_writes"][0]["outcomes"]) == 2
        assert "repeated_outcomes_for_one_command_id" in report["signals_not_verdicts"]

    def test_event_receipts_link_through_value_command_id_in_actual_schema(self) -> None:
        self.command("first", 27)
        self.state(
            "receipts/user-on-27/f32c0d",
            {
                "event_id": "user-on-27",
                "target": "obsidian",
                "type": "obsidian.update_note",
                "digest": "f32c0d",
                "command_id": "first",
                "decision_id": "dfirst",
                "at": "2026-10-27T08:00:00+00:00",
            },
        )
        report = self.report()
        assert report["obsidian_writes"][0]["event_receipts"] == 1

    def test_receipts_are_counted_by_the_command_that_caused_the_effect(self) -> None:
        self.command("first", 27)
        self.command("second", 28)
        self.receipt("evt1", "a" * 32, "first")
        self.receipt("evt2", "a" * 32, "first")
        self.state("receipts/evt3/" + "b" * 32, {"event_id": "evt3", "target": "obsidian"})
        by_command = {item["command_id"]: item for item in self.report()["obsidian_writes"]}
        assert by_command["first"]["event_receipts"] == 2
        assert by_command["second"]["event_receipts"] == 0

    def test_utc_bucket_and_sort_not_local_timestamp_prefix(self) -> None:
        self.command("local", 28, issued_at="2026-10-28T00:30:00+08:00")
        self.command("zulu", 27, issued_at="2026-10-27T18:00:00Z")
        report = self.report()
        assert [item["command_id"] for item in report["obsidian_writes"]] == ["local", "zulu"]
        assert report["counts_per_day"]["writes"] == {"2026-10-27": 2}

    def test_older_command_with_outcome_in_window_is_visible(self) -> None:
        self.command("old", 26)
        self.event(1, "command.outcome", 28, cause="old")
        report = self.report()
        assert report["obsidian_writes"][0]["command_id"] == "old"
        assert report["obsidian_writes"][0]["issued_in_window"] is False
        assert report["counts_per_day"]["writes"] == {}
        assert report["counts_per_day"]["write_outcomes"] == {"2026-10-28": 1}
        assert any("older_write_command" in signal for signal in report["signals_not_verdicts"])

    def test_fresh_notice_without_new_write_is_not_misclassified(self) -> None:
        self.command("first", 27)
        self.command("notice", 28, operation="ui.notify")
        report = self.report()
        assert report["counts_per_day"]["writes"] == {"2026-10-27": 1}
        assert report["counts_per_day"]["notifications"] == {"2026-10-28": 1}
        assert len(report["obsidian_writes"]) == 1

    def test_recurring_plan_evidence_exposes_no_plan_body(self) -> None:
        self.state(
            "surface/plans/private-plan",
            {
                "status": "active",
                "steps": [
                    {
                        "every": "P1D",
                        "command": {
                            "type": "obsidian.update_note",
                            "args": {"content": "PRIVATE_NOTE_TEXT"},
                        },
                    }
                ],
            },
        )
        report = self.report()
        assert report["recurring_plans"][0]["obsidian_effect"]
        assert "private-plan" not in json.dumps(report)
        assert "PRIVATE_NOTE_TEXT" not in json.dumps(report)

    def test_invalid_selected_record_never_masquerades_as_no_command(self) -> None:
        with sqlite3.connect(self.path) as connection:
            connection.execute(
                "INSERT INTO state VALUES ('me', 'commands/bad', '[1,2]', 1, '', '{}')"
            )
        with self.assertRaisesRegex(ValueError, "not a JSON object"):  # noqa: PT027
            self.report()

    def test_null_json_is_actionable_error(self) -> None:
        with sqlite3.connect(self.path) as connection:
            connection.execute("INSERT INTO state VALUES ('me', 'commands/bad', NULL, 1, '', NULL)")
        with self.assertRaisesRegex(ValueError, "no JSON text"):  # noqa: PT027
            self.report()

    def test_empty_space_is_not_evidence_of_no_writes(self) -> None:
        with self.assertRaisesRegex(ValueError, "no records in selected space"):  # noqa: PT027
            self.report()

    def test_missing_database_is_not_created(self) -> None:
        missing = self.path.parent / "missing.sqlite"
        with self.assertRaisesRegex(ValueError, "not an existing regular file"):  # noqa: PT027
            diagnose(missing, start=date(2026, 10, 27))
        assert not missing.exists()


if __name__ == "__main__":
    unittest.main()
