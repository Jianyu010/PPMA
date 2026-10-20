"""The five lanes of the #784 experiment, assembled from the per-domain modules.

Every lane workspace holds three projects: `project/` (the seed and its same-task and
same-project follow-ups), `sibling/` (another project in the same domain) and `other/` (the next
lane's sibling project, for the unrelated follow-up). All arms start from the same post-seed
workspace, so the only difference between arms is what the model has in its context.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from scripts.session_experiment import lane_code, lane_course, lane_health, lane_mail, lane_trip
from scripts.session_experiment.common import Domain, Files, Lane, Task

Module = tuple[str, Callable[[], tuple[Files, Task, Task, Task]], Callable[[str], Domain]]
MODULES: list[Module] = [
    ("code", lane_code.project, lane_code.sibling),
    ("trip", lane_trip.project, lane_trip.sibling),
    ("course", lane_course.project, lane_course.sibling),
    ("health", lane_health.project, lane_health.sibling),
    ("mail", lane_mail.project, lane_mail.sibling),
]


def lanes() -> list[Lane]:
    """All lanes, in a fixed order."""
    out = []
    for i, (name, project, sibling) in enumerate(MODULES):
        files, seed, same_task, same_project = project()
        same = sibling("sibling")
        other = MODULES[(i + 1) % len(MODULES)][2]("other")
        out.append(
            Lane(
                name,
                files | same.files | other.files,
                seed,
                {
                    "same_task": same_task,
                    "same_project": same_project,
                    "same_domain": same.task,
                    "unrelated": other.task,
                },
            )
        )
    return out


def write_workspace(lane: Lane, root: Path) -> None:
    """Materialise a lane's files under `root`."""
    for rel, text in lane.files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
