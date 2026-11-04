"""The fake agent's scripted decisions every GUI scenario backend boots with (#1293).

A separate module because two launchers need it: :mod:`gui_entrypoint` (the scenario worker)
and :mod:`gui_browser` (the `--spawn-fake` standalone command), which must not import each
other. Its first decision answers the first thing a case submits with one fixed ``ui.ask``, so
the feed shows a question a case can click; every later decision is silent, so answering that
question cannot seed another. The question and its option texts are this fixture, not localized
GUI chrome — a case clicks the same option in both languages, exactly as it types the same text.
The journey script (#2046) extends the same shape: one substantive converse reply, a second
question after the first is answered, then silence.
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

JOURNEY_REPLY = (
    "PPMA's scripted journey reply: the Atlas summary carries milestones, "
    "risks and the next check-in, drawn from the request alone."
)
"""The substantive feed reply the journey case must observe after its request (#2046)."""

JOURNEY_QUESTION = "File the Atlas summary under Personal instead?"
"""The second seeded question: the first is answered, this one is dismissed (#2046)."""

JOURNEY_SCRIPT: dict[str, Any] = {
    # The request's converse turn answers with one fixed substantive sentence, the same in both
    # languages (a fixture, like the request text the case types).
    "converse.reply": [JOURNEY_REPLY],
    "command.decide": [
        SEED_SCRIPT["command.decide"][0],
        {
            # Answering the first question wakes the Commander again: it asks one more, which
            # the journey dismisses. Every later decision is silent.
            "review": "the follow-up also needs the owner's own decision",
            "commands": [
                {
                    "target": "inbox",
                    "type": "ui.ask",
                    "args": {
                        "question": JOURNEY_QUESTION,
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
        SEED_SCRIPT["command.decide"][1],
    ],
}
"""The journey backend's script: a substantive reply, two questions, then silence (#2046)."""
