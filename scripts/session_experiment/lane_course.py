"""Lane 3, coursework: computing grades from a syllabus policy."""

from __future__ import annotations

import csv
import io
import json
import random
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from scripts.session_experiment.common import Domain, Files, Task, half_up, read_json


@dataclass(frozen=True)
class Policy:
    """A course grading policy."""

    hw_count: int
    hw_max: int
    drop_lowest: bool
    late_points: int  # points off per late day
    late_cap: int | None  # more late days than this scores 0
    quiz_count: int
    quiz_max: int
    weights: tuple[int, int, int, int]  # hw, quiz, midterm, final
    final_floor: int | None  # final exam below this is F
    letters: tuple[tuple[str, int], ...]


CS101 = Policy(6, 10, True, 1, 3, 4, 20, (30, 20, 20, 30), 40,
               (("A", 90), ("B", 80), ("C", 70), ("D", 60)))  # fmt: skip
HIST210 = Policy(5, 20, False, 2, None, 0, 0, (40, 0, 25, 35), None,
                 (("A", 93), ("A-", 90), ("B+", 87), ("B", 83), ("B-", 80), ("C", 70)))  # fmt: skip

Student = dict[str, int | str]


def _students(rng: random.Random, prefix: str, n: int, p: Policy) -> list[Student]:
    out: list[Student] = []
    for i in range(1, n + 1):
        s: Student = {"id": f"{prefix}{i:02d}"}
        skill = rng.uniform(0.45, 0.98)
        for h in range(1, p.hw_count + 1):
            s[f"hw{h}"] = max(0, min(p.hw_max, round(p.hw_max * rng.gauss(skill, 0.12))))
        for q in range(1, p.quiz_count + 1):
            s[f"q{q}"] = max(0, min(p.quiz_max, round(p.quiz_max * rng.gauss(skill, 0.1))))
        s["midterm"] = max(0, min(100, round(100 * rng.gauss(skill, 0.1))))
        s["final"] = max(0, min(100, round(100 * rng.gauss(skill - 0.05, 0.15))))
        out.append(s)
    return out


def _late(rng: random.Random, students: list[Student], p: Policy) -> list[tuple[str, int, int]]:
    rows = []
    for s in students:
        for h in range(1, p.hw_count + 1):
            if rng.random() < 0.15:
                rows.append((str(s["id"]), h, rng.choice([1, 1, 2, 3, 4, 5])))
    return rows


def grade(
    s: Student, late: dict[tuple[str, int], int], p: Policy, waived: set[tuple[str, int]]
) -> tuple[Decimal, str]:
    """The percent (2 dp, half up) and letter one student earns."""
    sid = str(s["id"])
    hws: list[int] = []
    for h in range(1, p.hw_count + 1):
        score = int(s[f"hw{h}"])
        days = 0 if (sid, h) in waived else late.get((sid, h), 0)
        if p.late_cap is not None and days > p.late_cap:
            score = 0
        hws.append(max(0, score - days * p.late_points))
    if p.drop_lowest:
        hws.remove(min(hws))
    parts = [Decimal(sum(hws)) / (len(hws) * p.hw_max)]
    if p.quiz_count:
        quiz = sum(int(s[f"q{q}"]) for q in range(1, p.quiz_count + 1))
        parts.append(Decimal(quiz) / (p.quiz_count * p.quiz_max))
    else:
        parts.append(Decimal(0))
    parts += [Decimal(int(s["midterm"])) / 100, Decimal(int(s["final"])) / 100]
    pct = half_up(sum((w * x for w, x in zip(p.weights, parts, strict=True)), Decimal(0)))
    letter = next((name for name, cut in p.letters if pct >= cut), "F")
    if p.final_floor is not None and int(s["final"]) < p.final_floor:
        letter = "F"
    return pct, letter


def _scores_csv(students: list[Student], p: Policy) -> str:
    cols = ["id"] + [f"hw{h}" for h in range(1, p.hw_count + 1)]
    cols += [f"q{q}" for q in range(1, p.quiz_count + 1)] + ["midterm", "final"]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(cols)
    for s in students:
        writer.writerow([s[c] for c in cols])
    return buf.getvalue()


def _late_csv(rows: list[tuple[str, int, int]]) -> str:
    return "id,assignment,days_late\n" + "".join(f"{i},hw{h},{d}\n" for i, h, d in rows)


def _syllabus(title: str, p: Policy) -> str:
    hw = f"{p.hw_count} homework assignments, each out of {p.hw_max} points."
    late = f"A late homework loses {p.late_points} point(s) per day late (never below 0)"
    late += (
        f"; more than {p.late_cap} days late scores 0." if p.late_cap is not None else ", no cap."
    )
    drop = (
        "The lowest homework score (after late penalties) is dropped."
        if p.drop_lowest
        else "No homework is dropped."
    )
    quiz = (
        f"{p.quiz_count} quizzes, each out of {p.quiz_max}."
        if p.quiz_count
        else "There are no quizzes."
    )
    w = p.weights
    lines = [
        f"# {title} syllabus: grading",
        "",
        f"- {hw} Late days are in late.csv. {late}",
        f"- {drop} The homework component is the remaining points over the remaining maximum.",
        f"- {quiz} The quiz component is total points over total maximum.",
        "- Midterm and final are out of 100.",
        f"- Weights: homework {w[0]}%, quizzes {w[1]}%, midterm {w[2]}%, final {w[3]}%.",
        "- The course percent is the weighted sum, rounded to 2 decimals, half up.",
        "- Letters by percent: "
        + ", ".join(f"{n} >= {c}" for n, c in p.letters)
        + ", otherwise F.",
    ]
    if p.final_floor is not None:
        lines.append(f"- A final exam score below {p.final_floor} is an F regardless of percent.")
    return "\n".join(lines) + "\n"


RNG_SEED = 784


def _data(
    prefix: str, n: int, p: Policy, seed: int
) -> tuple[list[Student], dict[tuple[str, int], int], list[tuple[str, int, int]]]:
    rng = random.Random(seed)
    students = _students(rng, prefix, n, p)
    rows = _late(rng, students, p)
    return students, {(i, h): d for i, h, d in rows}, rows


CS_STUDENTS, CS_LATE, CS_LATE_ROWS = _data("S", 18, CS101, RNG_SEED)
CS_WAIVED = {(i, h) for i, h, _ in CS_LATE_ROWS[::3]}
HIST_STUDENTS, HIST_LATE, HIST_LATE_ROWS = _data("H", 15, HIST210, RNG_SEED + 1)


def grades_rows(
    students: list[Student], late: dict[tuple[str, int], int], p: Policy,
    waived: set[tuple[str, int]],
) -> list[list[str]]:  # fmt: skip
    """The grades.csv rows a policy implies."""
    rows = [["id", "percent", "letter"]]
    for s in sorted(students, key=lambda s: str(s["id"])):
        pct, letter = grade(s, late, p, waived)
        rows.append([str(s["id"]), f"{pct:.2f}", letter])
    return rows


def _check_csv(path: Path, want: list[list[str]]) -> tuple[bool, str]:
    if not path.is_file():
        return False, f"missing {path.name}"
    got = [
        [c.strip() for c in r]
        for r in csv.reader(io.StringIO(path.read_text(encoding="utf-8")))
        if r
    ]
    if got == want:
        return True, "ok"
    wrong = sum(1 for a, b in zip(got, want, strict=False) if a != b) + abs(len(got) - len(want))
    return False, f"{wrong} of {len(want)} rows differ"


def at_risk() -> list[str]:
    """Students below 70% or with a 0 on the midterm or final, under the plain policy."""
    out = []
    for s in sorted(CS_STUDENTS, key=lambda s: str(s["id"])):
        pct, _ = grade(s, CS_LATE, CS101, set())
        if pct < 70 or int(s["midterm"]) == 0 or int(s["final"]) == 0:
            out.append(str(s["id"]))
    return out


def _risk(root: Path, before: Path) -> tuple[bool, str]:
    data, why = read_json(root / "project/course/at_risk.json")
    if why:
        return False, why
    want = at_risk()
    return (True, "ok") if data == want else (False, f"want {len(want)} ids, got {data!r:.80}")


def project() -> tuple[Files, Task, Task, Task]:
    """CS101 with its seed, same-task and same-project tasks."""
    files = {
        "project/course/syllabus.md": _syllabus("CS101", CS101),
        "project/course/scores.csv": _scores_csv(CS_STUDENTS, CS101),
        "project/course/late.csv": _late_csv(CS_LATE_ROWS),
        "project/course/extensions.txt": "".join(f"{i} hw{h}\n" for i, h in sorted(CS_WAIVED)),
    }
    plain = grades_rows(CS_STUDENTS, CS_LATE, CS101, set())
    waived = grades_rows(CS_STUDENTS, CS_LATE, CS101, CS_WAIVED)
    seed = Task(
        "course.seed",
        "Compute CS101 final grades in project/course/: apply syllabus.md to scores.csv and "
        "late.csv (ignore extensions.txt for now) and write project/course/grades.csv with "
        "header `id,percent,letter`, one row per student sorted by id, percent with exactly 2 "
        "decimals.",
        lambda root, before: _check_csv(root / "project/course/grades.csv", plain),
    )
    same_task = Task(
        "course.waive",
        "CS101 policy update (project/course/): the late penalty is waived for each "
        "(student, assignment) pair listed in extensions.txt, as if that homework was on time. "
        "Everything else in syllabus.md is unchanged. Recompute project/course/grades.csv "
        "(header `id,percent,letter`, sorted by id, percent with exactly 2 decimals).",
        lambda root, before: _check_csv(root / "project/course/grades.csv", waived),
    )
    same_project = Task(
        "course.risk",
        "For CS101 (project/course/), write project/course/at_risk.json: a JSON list of the ids "
        "of students whose course percent under syllabus.md (no extensions) is below 70, or who "
        "scored 0 on the midterm or the final, sorted by id.",
        _risk,
    )
    return files, seed, same_task, same_project


def sibling(base: str) -> Domain:
    """HIST210, another course with a different policy."""
    files = {
        f"{base}/course/syllabus.md": _syllabus("HIST210", HIST210),
        f"{base}/course/scores.csv": _scores_csv(HIST_STUDENTS, HIST210),
        f"{base}/course/late.csv": _late_csv(HIST_LATE_ROWS),
    }
    want = grades_rows(HIST_STUDENTS, HIST_LATE, HIST210, set())
    task = Task(
        "course.hist",
        f"Compute HIST210 final grades in {base}/course/: apply syllabus.md there to scores.csv "
        f"and late.csv and write {base}/course/grades.csv with header `id,percent,letter`, one "
        "row per student sorted by id, percent with exactly 2 decimals.",
        lambda root, before: _check_csv(root / base / "course/grades.csv", want),
    )
    return Domain(files, task)


if __name__ == "__main__":
    print(json.dumps({"at_risk": at_risk(), "waived": len(CS_WAIVED)}))
