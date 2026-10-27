"""The Core's mission framing and answer shape (ADR-0028 decision 4, #763).

The prompts doc §8 is the text; this module is where the Core owns it. The Runtime copies both
onto every ``DispatchEnvelope``, and HyperAgent renders them for its engine: no harness or agent
adapter holds task text of its own (ADR-0028 decision 4).

The answer schema comes from the shared ``ports.mission.MissionAnswer`` model rather than a copy,
so the Core's advertised contract and every harness's validation cannot drift. A harness may add
a field of its own capability — ``WorkspaceHarness`` adds the files it produced — but never task
or domain text.
"""

from typing import Any

from ppma.hyper_agent.ports.mission import MissionAnswer

MISSION_FRAMING = (
    "You are carrying out one task for PPMA. Work only toward the goal, with the context given "
    "and the tools allowed. You cannot change PPMA's memory or act on apps directly: anything "
    "you want done is a proposal PPMA will review.\n\n"
    "Report what you found and did, the evidence for it, and any commands or plan you propose. "
    "The app commands under EFFECTS are not functions you can call: to have one run, propose "
    "it under `proposed.commands` (`target` the app id, `type` the command name) and PPMA "
    "decides. Put what the goal asks you to produce (a brief, a draft, an answer) in "
    "`report` or in the proposed command's `args`.\n\n"
    'Answer `"completed"` when you produced what the goal asks for, even if delivering it '
    'needs a proposed command; `"failed"` only when you could not produce it.\n\n'
    "For the next task on this same work, write `report_for_worker`: what you did and found, in "
    "at most 200 words, never raw tool output; and `handoff_note`: the facts and next steps it "
    "will need, in at most 200 words. Set `handoff_applied` to `true` if the earlier work you "
    "were given (a handoff note or earlier messages on this work) applied to this task, `false` "
    "if it did not, and `null` if you were given none. PPMA reviews all three.\n\n"
    "Answer only with JSON in the requested shape."
)
"""The mission framing (prompts doc §8): what the mission is, that its answer is a proposal, and
what to report. The Core supplies it; no adapter writes it."""

MISSION_ANSWER_SCHEMA: dict[str, Any] = MissionAnswer.model_json_schema()
"""The mission answer's JSON schema (prompts doc §8): the shared ``MissionAnswer`` shape."""
