"""No-write, no-note-text incident correlation for issue #1851."""

import json
import sqlite3
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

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
        self, ident: str, day: int, *, operation: str = "obsidian.update_note"
    ) -> None:
        self.state(
            f"commands/{ident}",
            {
                "command_id": ident,
                "decision_id": f"d{ident}",
                "type": operation,
                "target": "obsidian" if operation.startswith("obsidian") else "inbox",
                "issued_at": f"2026-10-{day:02d}T08:00:00+00:00",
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
        try:
            self.report()
        except ValueError as exc:
            assert "not a JSON object" in str(exc)
        else:
            raise AssertionError("invalid state record was silently accepted")

    def test_missing_database_is_not_created(self) -> None:
        missing = self.path.parent / "missing.sqlite"
        try:
            diagnose(missing, start=date(2026, 10, 27))
        except ValueError as exc:
            assert "not an existing regular file" in str(exc)
        else:
            raise AssertionError("missing database unexpectedly accepted")
        assert not missing.exists()


if __name__ == "__main__":
    unittest.main()
