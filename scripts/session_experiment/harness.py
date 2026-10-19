"""Run the #784 experiment for one lane: seed session, handoff note, then three arms per follow-up.

Live only (it spends tokens); never part of `make check`. Needs `opencode` on PATH with the
model configured. Usage, from the repository root:

    python3 -m scripts.session_experiment.harness --lane code --out OUT --model GLM-5.3

Arms per follow-up, each from the same post-seed workspace:
- `resume`: fork of the seed session (`opencode run --session <seed> --fork`), so every
  follow-up continues the same history and none sees another follow-up.
- `fresh`: a new session with the follow-up prompt alone.
- `handoff`: a new session with the seed session's own handoff note prepended.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from scripts.session_experiment.common import GRADES, Lane, Task
from scripts.session_experiment.fixtures import lanes, write_workspace

SUFFIX = (
    "\n\nWork only inside the current folder. When you are finished, reply with one line: DONE."
)
HANDOFF_ASK = (
    "Write a handoff note for a colleague who will continue work in this folder without access "
    "to this conversation: what the project is, where the key files and rules are, what you did "
    "and how it turned out, and anything left open or tricky. At most 200 words. Reply with the "
    "note only. Do not use tools and do not change any file."
)
ARMS = ("resume", "fresh", "handoff")


@dataclass
class Run:
    """One opencode run and what it cost."""

    lane: str
    kind: str  # seed | handoff_note | followup
    grade: str
    arm: str
    rep: int
    task: str
    session: str = ""
    ok: bool = False
    why: str = ""
    rc: int = 0
    wall_s: float = 0.0  # the attempt that ran; a lock retry ends before any model call
    attempts: int = 0
    steps: int = 0
    tools: int = 0
    input_miss: int = 0
    cache_read: int = 0
    cache_write: int = 0
    output: int = 0
    reasoning: int = 0
    text: str = ""
    errors: list[str] = field(default_factory=list)


def parse_events(lines: list[str], run: Run) -> None:
    """Fold opencode `--format json` events into the run's totals."""
    texts: list[str] = []
    for line in lines:
        try:
            event: dict[str, Any] = json.loads(line)
        except ValueError:
            continue
        run.session = run.session or str(event.get("sessionID", ""))
        part = event.get("part") or {}
        kind = event.get("type")
        if kind == "step_finish":
            tokens = part.get("tokens") or {}
            cache = tokens.get("cache") or {}
            run.steps += 1
            run.input_miss += int(tokens.get("input") or 0)
            run.output += int(tokens.get("output") or 0)
            run.reasoning += int(tokens.get("reasoning") or 0)
            run.cache_read += int(cache.get("read") or 0)
            run.cache_write += int(cache.get("write") or 0)
        elif kind == "tool_use":
            run.tools += 1
        elif kind == "text":
            texts.append(str(part.get("text", "")))
        elif kind == "error":
            run.errors.append(json.dumps(event)[:300])
    run.text = "\n".join(texts).strip()


def opencode(
    ws: Path, prompt: str, model: str, fork_of: str | None, timeout: int, log: Path, run: Run
) -> None:
    """Run opencode once in `ws`, retrying the local-DB lock error at start."""
    argv = ["opencode", "run", "--format", "json", "--auto", "-m", f"csi-provider/{model}"]
    if fork_of:
        argv += ["--session", fork_of, "--fork"]
    argv.append(prompt)
    for attempt in range(4):
        run.attempts = attempt + 1
        start = time.monotonic()
        try:
            done = subprocess.run(argv, cwd=ws, capture_output=True, text=True, timeout=timeout)
            out, err, rc = done.stdout, done.stderr, done.returncode
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err, rc = "timeout", 124
        run.wall_s = round(time.monotonic() - start, 1)
        if rc and "database is locked" in err and not out.strip() and attempt < 3:
            time.sleep(random.uniform(5, 15))
            continue
        break
    run.rc = rc
    log.write_text(out + ("\n#STDERR\n" + err[-4000:] if err else ""), encoding="utf-8")
    parse_events(out.splitlines(), run)
    if rc:
        run.errors.append(f"rc={rc}: {err.strip()[-300:]}")


def restore(snapshot: Path, ws: Path) -> None:
    """Reset the workspace to the post-seed snapshot."""
    shutil.rmtree(ws, ignore_errors=True)
    shutil.copytree(snapshot, ws, symlinks=True)


def spent(out: Path) -> int:
    """Uncached input plus output tokens over every lane so far (the spend cap's measure)."""
    total = 0
    for path in out.glob("*/results.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                break  # another lane is mid-append; its last line is not complete yet
            total += row["input_miss"] + row["output"] + row["reasoning"]
    return total


def record(out: Path, lane: Lane, run: Run) -> None:
    with (out / lane.name / "results.jsonl").open("a") as fh:
        fh.write(json.dumps(asdict(run)) + "\n")
    print(
        f"[{lane.name}] {run.kind} {run.grade} {run.arm} r{run.rep}: ok={run.ok} "
        f"miss={run.input_miss} hit={run.cache_read} out={run.output} steps={run.steps} "
        f"tools={run.tools} {run.wall_s}s {run.why}",
        flush=True,
    )


def verify(task: Task, ws: Path, before: Path, run: Run) -> None:
    try:
        run.ok, run.why = task.verify(ws, before)
    except Exception as exc:  # a verifier must never crash the lane
        run.ok, run.why = False, f"verifier error: {exc!r}"[:200]


def run_lane(lane: Lane, out: Path, model: str, reps: int, timeout: int, cap: int) -> None:
    """Seed, handoff note, then reps x grades x arms follow-ups."""
    base = out / lane.name
    ws, snap, logs = base / "ws", base / "snapshot", base / "logs"
    if base.exists():
        sys.exit(f"{base} exists; use a new --out")
    logs.mkdir(parents=True)
    write_workspace(lane, ws)
    pristine = base / "pristine"
    shutil.copytree(ws, pristine)

    seed = Run(lane.name, "seed", "", "seed", 0, lane.seed.id)
    opencode(ws, lane.seed.prompt + SUFFIX, model, None, timeout, logs / "seed.jsonl", seed)
    verify(lane.seed, ws, pristine, seed)
    record(out, lane, seed)
    if not seed.session:
        sys.exit(f"[{lane.name}] seed produced no session; see {logs / 'seed.jsonl'}")
    shutil.copytree(ws, snap, symlinks=True)

    note = Run(lane.name, "handoff_note", "", "handoff", 0, lane.seed.id)
    opencode(ws, HANDOFF_ASK, model, seed.session, timeout, logs / "handoff.jsonl", note)
    record(out, lane, note)
    (base / "handoff.md").write_text(note.text + "\n", encoding="utf-8")

    for rep in range(1, reps + 1):
        for grade in GRADES:
            task = lane.followups[grade]
            arms = list(ARMS)
            random.Random(f"{lane.name}/{rep}/{grade}").shuffle(arms)
            for arm in arms:
                if spent(out) > cap:
                    print(f"[{lane.name}] spend cap {cap} reached; stopping", flush=True)
                    return
                restore(snap, ws)
                run = Run(lane.name, "followup", grade, arm, rep, task.id)
                prompt = task.prompt + SUFFIX
                if arm == "handoff":
                    prompt = (
                        "Handoff note from the previous session in this folder:\n---\n"
                        f"{note.text}\n---\n\n{prompt}"
                    )
                fork = seed.session if arm == "resume" else None
                log = logs / f"{rep}-{grade}-{arm}.jsonl"
                opencode(ws, prompt, model, fork, timeout, log, run)
                verify(task, ws, snap, run)
                record(out, lane, run)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lane", required=True, choices=[lane.name for lane in lanes()])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model", default="GLM-5.3")
    parser.add_argument("--reps", type=int, default=2)
    parser.add_argument("--timeout", type=int, default=900, help="seconds per run")
    parser.add_argument(
        "--cap", type=int, default=6_000_000, help="stop when uncached input + output tokens "
        "over all lanes in --out exceed this"
    )  # fmt: skip
    args = parser.parse_args()
    lane = next(lane for lane in lanes() if lane.name == args.lane)
    run_lane(lane, args.out.resolve(), args.model, args.reps, args.timeout, args.cap)


if __name__ == "__main__":
    main()
