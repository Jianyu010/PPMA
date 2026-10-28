"""The fake agent's scripted decisions every GUI scenario backend boots with (#1293).

A separate module because two launchers need it: :mod:`gui_entrypoint` (the scenario worker)
and :mod:`gui_browser` (the `--spawn-fake` standalone command), which must not import each
other. Its first decision answers the first thing a case submits with one fixed ``ui.ask``, so
the feed shows a question a case can click; every later decision is silent, so answering that
question cannot seed another. The question and its option texts are this fixture, not localized
GUI chrome — a case clicks the same option in both languages, exactly as it types the same text.
"""

from __future__ import annotations

from typing import Any

SEEDED_OPTIONS = ("File it", "Not now")
"""The seeded question's answers: exact button names in the feed card."""

SEED_SCRIPT: dict[str, Any] = {
    "command.decide": [
        {
            "review": "the seeded request needs the owner's own decision",
            "commands": [
                {
                    # The owner's space rewrites every ui.ask to PPMA's own inbox (#738), which
                    # is the one app the feed lists a question for.
                    "target": "inbox",
                    "type": "ui.ask",
                    "args": {
                        "question": "File the Atlas summary under Work?",
                        "options": list(SEEDED_OPTIONS),
                        "allow_free_text": False,
                    },
                    "about": [],
                    "confidence": 0.8,
                    "reason": "the owner decides",
                    "expires_at": None,
                }
            ],
            "dispatch": None,
            "plans": [],
            "unmet": [],
            "silence": None,
        },
        {
            # Every later decision (the answer wakes the Commander again) issues nothing, so
            # answering the seeded question cannot seed another one.
            "review": "nothing to do",
            "commands": [],
            "dispatch": None,
            "plans": [],
            "unmet": [],
            "silence": "nothing worth doing",
        },
    ]
}
"""The fake agent's script for the GUI lane: one answerable question, then silence."""
