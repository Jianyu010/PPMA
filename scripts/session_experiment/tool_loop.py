"""#786 toolmission: does a tool-stripped transcript keep its edge for tool missions?

#871 measured, for one-shot calls without tools, that replaying a Worker transcript is far
cheaper than a fresh call and no less correct. This probe asks whether that carries over to
*tool-using* missions when raw tool output is stripped from the stored transcript.

A minimal OpenAI-tools agent loop (tools: read_file, write_file, list_dir, run) replays the
whole conversation on every step, as opencode does. Per lane (the #784 fixtures): one seed
mission, then follow-ups at grades same_task and same_project, `--reps` repetitions, three arms
per follow-up, each from the same restored post-seed workspace:

- `fresh`: framing + follow-up prompt.
- `transcript`: framing + a base message (the lane's file list and the seed's goal) + the seed's
  <=200-word report + a verdict line + change-stating delta messages + the follow-up; each its
  own message; no tool output.
- `raw`: the seed's full conversation including all tool calls/results, then the follow-up.

Live only (it spends tokens through the gateway). Usage, from the repository root:

    python3 -m scripts.session_experiment.tool_loop --smoke
    python3 -m scripts.session_experiment.tool_loop --lane code --lane mail
    python3 -m scripts.session_experiment.tool_loop --summarize
"""

from __future__ import annotations

import argparse
import copy
import json
import random
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts.session_experiment.common import Lane, Task
from scripts.session_experiment.fixtures import lanes, write_workspace

URL = "http://127.0.0.1:18081/v1"
MODEL = "GLM-5.3"
GRADES = ("same_task", "same_project")
ARMS = ("raw", "fresh", "transcript")  # raw first: it resumes the seed's warm cache prefix
HIT_PRICE = 0.1
RUN_TIMEOUT = 30
RUN_CAP = 4000
READ_CAP = 16000
MAX_TOKENS = 8192
MAX_STEPS = 50
WALL_CAP = 1500
MISSION_BUDGET = 650_000
MIN_USEFUL = 150_000
CAP = 5_000_000
Message = dict[str, Any]

SYSTEM = (
    "You are PPMA's mission agent. You work alone in one workspace folder, one task at a time, "
    "using the tools read_file, write_file, list_dir and run. Tool paths are relative to the "
    "workspace folder. The run nonce in the first message identifies the current run. When the "
    "task is done, stop calling tools and reply with a final message that begins with the line "
    "DONE, followed by a report of at most 200 words: what the task was, what you changed, how "
    "you verified it, and anything left open."
)
SUFFIX = (
    "\n\nWork only inside the current folder. When you are finished, reply with one line: DONE."
)

_TOOLS: list[Message] = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a workspace file's text content (long files are truncated).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path relative to the workspace"}
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write a workspace file, creating parent folders; overwrites.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path in the workspace"},
                    "content": {"type": "string", "description": "Full file content to write"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List one directory's entries, sorted; directories get a trailing '/'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory relative to the workspace"}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run",
            "description": "Run a shell command in the workspace (30 s timeout, output "
            "capped at 4000 characters).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command to run"}
                },
                "required": ["command"],
            },
        },
    },
]


def nonce_msg() -> Message:
    return {
        "role": "user",
        "content": f"[run {time.time_ns():x}-{random.randrange(1 << 32):08x}]",
    }


def chat(url: str, model: str, messages: list[Message], max_tokens: int) -> dict[str, Any]:
    """One OpenAI-compatible call with tools; retry and usage parsing as in delta_layers."""
    payload = json.dumps(
        {"model": model, "messages": messages, "tools": _TOOLS, "max_tokens": max_tokens}
    ).encode()
    last = ""
    for attempt in range(5):
        start = time.monotonic()
        try:
            req = urllib.request.Request(
                f"{url}/chat/completions", payload, {"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=600) as resp:
                data = json.load(resp)
            choice = data["choices"][0]
            usage = data.get("usage") or {}
            prompt = int(usage.get("prompt_tokens") or 0)
            details = usage.get("prompt_tokens_details") or {}
            cached = int(details.get("cached_tokens") or usage.get("prompt_cache_hit_tokens") or 0)
            completion = int(usage.get("completion_tokens") or 0)
            if cached > prompt:  # the gateway counts cached tokens outside prompt_tokens
                miss, prompt = prompt, prompt + cached
            else:
                miss = prompt - cached
            return {
                "message": choice["message"],
                "finish": str(choice.get("finish_reason") or ""),
                "prompt": prompt,
                "cached": cached,
                "miss": miss,
                "completion": completion,
                "wall_s": round(time.monotonic() - start, 1),
            }
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode("utf-8", "replace")
            if 400 <= exc.code < 500 and exc.code not in (408, 429):
                raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
            last = f"HTTP {exc.code}: {detail}"
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            last = repr(exc)[:300]
        if attempt == 4:
            raise RuntimeError(f"chat failed after 5 attempts: {last}")
        time.sleep(10 * (attempt + 1))
    raise AssertionError("unreachable")


def _inside(ws: Path, path: str) -> Path | None:
    """The resolved path if it stays inside `ws`, else None."""
    try:
        p = (ws / path).resolve()
        p.relative_to(ws.resolve())
    except (ValueError, OSError):
        return None
    return p


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n…[truncated, {len(text)} chars total]"


def execute(ws: Path, name: str, args: dict[str, Any] | None) -> str:
    """Run one tool call in the workspace and return its result text."""
    if args is None:
        return "error: tool arguments are not a JSON object"
    if name == "read_file":
        path = str(args.get("path") or "")
        p = _inside(ws, path)
        if p is None or not p.is_file():
            return f"error: no file at {path!r}"
        return _cap(p.read_text(encoding="utf-8", errors="replace"), READ_CAP)
    if name == "write_file":
        path, content = str(args.get("path") or ""), str(args.get("content") or "")
        p = _inside(ws, path)
        if p is None:
            return f"error: {path!r} escapes the workspace"
        if p.is_dir():
            return f"error: {path!r} is a directory"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"wrote {len(content)} chars to {path}"
    if name == "list_dir":
        path = str(args.get("path") or ".")
        p = _inside(ws, path)
        if p is None or not p.is_dir():
            return f"error: no directory at {path!r}"
        entries = sorted(e.name + "/" if e.is_dir() else e.name for e in p.iterdir())
        return _cap("\n".join(entries) or "(empty)", READ_CAP)
    if name == "run":
        command = str(args.get("command") or "")
        try:
            done = subprocess.run(
                command, shell=True, cwd=ws, capture_output=True, text=True, timeout=RUN_TIMEOUT
            )
            head, out = f"rc={done.returncode}", done.stdout
            if done.stderr:
                out += f"\n#STDERR\n{done.stderr}"
        except subprocess.TimeoutExpired as exc:
            head = f"rc=timeout({RUN_TIMEOUT}s)"
            out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            err = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
            out += f"\n#STDERR\n{err}" if err else ""
        return head + "\n" + (_cap(out.strip() or "(no output)", RUN_CAP))
    return f"error: unknown tool {name!r}"


@dataclass
class Mission:
    """One agent mission: totals, per-step usage and the final conversation."""

    steps: int = 0
    tools: int = 0
    prompt: int = 0
    cached: int = 0
    miss: int = 0
    completion: int = 0
    wall_s: float = 0.0
    final_text: str = ""
    aborted: str = ""
    errors: list[str] = field(default_factory=list)
    per_step: list[dict[str, Any]] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)


def mission(
    url: str, model: str, ws: Path, messages: list[Message], budget: int, max_steps: int = MAX_STEPS
) -> Mission:
    """Run the tool loop until the model stops calling tools or a bound is hit."""
    res = Mission()
    msgs = copy.deepcopy(messages)
    start = time.monotonic()
    while res.steps < max_steps:
        if res.prompt + res.completion >= budget:
            res.aborted = "mission token budget"
            break
        if time.monotonic() - start > WALL_CAP:
            res.aborted = "mission wall cap"
            break
        try:
            call = chat(url, model, msgs, MAX_TOKENS)
        except (RuntimeError, OSError, ValueError) as exc:
            res.errors.append(f"chat failed: {exc!r}"[:300])
            res.aborted = "chat error"
            break
        res.steps += 1
        res.prompt += call["prompt"]
        res.cached += call["cached"]
        res.miss += call["miss"]
        res.completion += call["completion"]
        message = call["message"]
        content = message.get("content")
        tool_calls = message.get("tool_calls") or []
        assistant: Message = {"role": "assistant", "content": content or ""}
        if tool_calls:
            assistant["tool_calls"] = tool_calls
        msgs.append(assistant)
        res.per_step.append(
            {
                "i": res.steps,
                "prompt": call["prompt"],
                "cached": call["cached"],
                "miss": call["miss"],
                "completion": call["completion"],
                "finish": call["finish"],
                "tools": [str(tc.get("function", {}).get("name")) for tc in tool_calls],
                "wall_s": call["wall_s"],
            }
        )
        if not tool_calls:
            res.final_text = (content or "").strip()
            break
        for i, tc in enumerate(tool_calls):
            name = str(tc.get("function", {}).get("name") or "")
            raw = str(tc.get("function", {}).get("arguments") or "")
            try:
                args = json.loads(raw) if raw.strip() else {}
                if not isinstance(args, dict):
                    args = None
            except ValueError:
                args = None
            res.tools += 1
            out = execute(ws, name, args)
            if args is None:
                out = f"error: could not parse tool arguments: {raw[:120]}"
            msgs.append(
                {
                    "role": "tool",
                    "tool_call_id": str(tc.get("id") or f"call_{res.steps}_{i}"),
                    "content": out,
                }
            )
        if call["finish"] == "length" and not content:
            res.errors.append("step finished at the token cap with no content")
    else:
        res.aborted = res.aborted or "max steps"
    if res.steps >= max_steps and not res.final_text:
        res.aborted = res.aborted or "max steps"
    res.wall_s = round(time.monotonic() - start, 1)
    res.messages = msgs
    return res


def extract_report(text: str) -> tuple[str, bool]:
    """The report after the DONE line (or before it, or the whole text), and whether DONE came."""
    lines = text.splitlines()
    stripped = [ln.strip() for ln in lines]
    if "DONE" in stripped:
        i = stripped.index("DONE")
        after = "\n".join(lines[i + 1 :]).strip()
        if after:
            return after, True
        return "\n".join(lines[:i]).strip(), True
    return text.strip(), False


def cap_words(text: str, limit: int = 200) -> str:
    words = text.split()
    if len(words) <= limit:
        return text
    return " ".join(words[:limit]) + " …[truncated at 200 words]"


def _noise(rel: str) -> bool:
    return "__pycache__" in rel or rel.endswith((".pyc", ".pyo")) or rel.startswith(".git")


def _files_under(root: Path) -> list[str]:
    return [
        p.relative_to(root).as_posix()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not _noise(p.relative_to(root).as_posix())
    ]


def render_base(lane: Lane, pristine: Path) -> str:
    """The Worker base: the lane's file list and the seed's goal."""
    lines = [
        "Worker base: this lane's surface when the Worker was created.",
        "Goal of the mission that ran on this Worker:",
        f"  {lane.seed.prompt}",
        "Files in the workspace at that time:",
    ]
    lines += [f"  {f}" for f in _files_under(pristine)]
    return "\n".join(lines)


def render_deltas(lane: Lane, pristine: Path, snap: Path) -> list[str]:
    """One or two change-stating messages for what the seed mission changed."""
    touched = []
    for rel in _files_under(snap):
        old = pristine / rel
        if not old.is_file():
            touched.append(f"{rel} (added)")
        elif old.read_text(encoding="utf-8", errors="replace") != (snap / rel).read_text(
            encoding="utf-8", errors="replace"
        ):
            touched.append(f"{rel} (changed)")
    for rel in _files_under(pristine):
        if not (snap / rel).is_file():
            touched.append(f"{rel} (deleted)")
    first = (
        "Committed update: the mission's changes are now in the workspace: "
        + (", ".join(sorted(touched)) or "no files changed")
        + "."
    )
    second = (
        f"Committed update: the mission's task {lane.seed.id} is complete and its outcome is "
        "recorded above; nothing else has changed in the workspace since."
    )
    return [first, second]


def verify(task: Task, ws: Path, before: Path) -> tuple[bool, str]:
    try:
        return task.verify(ws, before)
    except Exception as exc:  # a verifier must never crash the run
        return False, f"verifier error: {exc!r}"[:200]


def spent(out: Path) -> int:
    """Prompt + completion tokens over every recorded run (the job's cap measure)."""
    total = 0
    for path in sorted(out.glob("*/results.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                break
            total += int(row.get("prompt") or 0) + int(row.get("completion") or 0)
    return total


def record(out: Path, lane: str, row: dict[str, Any]) -> None:
    (out / lane).mkdir(parents=True, exist_ok=True)
    with (out / lane / "results.jsonl").open("a") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    cost = row["miss"] + HIT_PRICE * row["cached"]
    print(
        f"[{lane}] {row['kind']} {row['grade']} {row['arm']} r{row['rep']}: ok={row['ok']} "
        f"cost={cost:,.0f} (miss={row['miss']:,} hit={row['cached']:,}) "
        f"out={row['completion']:,} steps={row['steps']} tools={row['tools']} "
        f"{row['wall_s']}s {row['aborted']} {row['why']}",
        flush=True,
    )


def _run_row(
    lane: str,
    kind: str,
    grade: str,
    arm: str,
    rep: int,
    task_id: str,
    r: Mission,
    ok: bool,
    why: str,
) -> dict[str, Any]:
    return {
        "lane": lane,
        "kind": kind,
        "grade": grade,
        "arm": arm,
        "rep": rep,
        "task": task_id,
        "ok": ok,
        "why": why,
        "steps": r.steps,
        "tools": r.tools,
        "prompt": r.prompt,
        "cached": r.cached,
        "miss": r.miss,
        "completion": r.completion,
        "wall_s": r.wall_s,
        "aborted": r.aborted,
        "errors": r.errors,
        "per_step": r.per_step,
    }


def run_lane(lane: Lane, out: Path, url: str, model: str, reps: int, cap: int) -> None:
    """Seed mission, then reps x grades x arms follow-ups, all under the global token cap."""
    base = out / lane.name
    if base.exists():
        sys.exit(f"{base} exists; use a new --out or remove it")
    logs = base / "logs"
    logs.mkdir(parents=True)
    ws, snap, pristine = base / "ws", base / "snapshot", base / "pristine"
    write_workspace(lane, ws)
    shutil.copytree(ws, pristine)

    left = cap - spent(out)
    seed = mission(
        url,
        model,
        ws,
        [
            {"role": "system", "content": SYSTEM},
            nonce_msg(),
            {"role": "user", "content": lane.seed.prompt + SUFFIX},
        ],
        budget=min(MISSION_BUDGET, left),
    )
    ok, why = verify(lane.seed, ws, pristine)
    report, done = extract_report(seed.final_text)
    row = _run_row(lane.name, "seed", "", "seed", 0, lane.seed.id, seed, ok, why)
    row["done_line"], row["report_words"] = done, len(report.split())
    record(out, lane.name, row)
    (logs / "seed.json").write_text(json.dumps(seed.messages, ensure_ascii=False), encoding="utf-8")
    if seed.steps == 0:
        sys.exit(f"[{lane.name}] seed never reached the model; see {logs / 'seed.json'}")
    shutil.copytree(ws, snap, symlinks=True)
    report = cap_words(report) or "(the mission produced no report)"
    (base / "seed_report.md").write_text(report + "\n", encoding="utf-8")
    verdict = (
        "Core verdict: accepted - the mission's task passed its automated check."
        if ok
        else f"Core verdict: rejected - the mission's task failed its automated check: {why}"
    )
    base_text = render_base(lane, pristine)
    deltas = render_deltas(lane, pristine, snap)
    print(f"[{lane.name}] seed ok={ok} report_words={row['report_words']}", flush=True)

    for rep in range(1, reps + 1):
        for grade in GRADES:
            task = lane.followups[grade]
            for arm in ARMS:
                left = cap - spent(out)
                if left < MIN_USEFUL:
                    print(
                        f"[{lane.name}] cap {cap:,} nearly spent ({spent(out):,} used, "
                        f"{left:,} left); stopping",
                        flush=True,
                    )
                    return
                shutil.rmtree(ws, ignore_errors=True)
                shutil.copytree(snap, ws, symlinks=True)
                followup = {"role": "user", "content": task.prompt + SUFFIX}
                if arm == "raw":
                    msgs = [*copy.deepcopy(seed.messages), followup]
                elif arm == "fresh":
                    msgs = [
                        {"role": "system", "content": SYSTEM},
                        nonce_msg(),
                        followup,
                    ]
                else:
                    msgs = [
                        {"role": "system", "content": SYSTEM},
                        nonce_msg(),
                        {"role": "user", "content": base_text},
                        {"role": "assistant", "content": report},
                        {"role": "user", "content": verdict},
                        {"role": "user", "content": deltas[0]},
                        {"role": "user", "content": deltas[1]},
                        followup,
                    ]
                r = mission(url, model, ws, msgs, budget=min(MISSION_BUDGET, left))
                ok, why = verify(task, ws, snap)
                record(
                    out,
                    lane.name,
                    _run_row(lane.name, "followup", grade, arm, rep, task.id, r, ok, why),
                )
                (logs / f"{rep}-{grade}-{arm}.json").write_text(
                    json.dumps(r.messages, ensure_ascii=False), encoding="utf-8"
                )


def smoke(out: Path, url: str, model: str) -> None:
    """A tiny tool mission plus a twice-sent probe, to check tools and usage parsing."""
    ws = Path(tempfile.mkdtemp(prefix="toolmission-smoke-"))
    try:
        (ws / "hello.txt").write_text("hello world\n", encoding="utf-8")
        r = mission(
            url,
            model,
            ws,
            [
                {"role": "system", "content": SYSTEM},
                nonce_msg(),
                {
                    "role": "user",
                    "content": "Call list_dir on '.', read hello.txt, then reply "
                    "with DONE and a one-sentence report.",
                },
            ],
            budget=100_000,
            max_steps=6,
        )
        row = _run_row("smoke", "smoke", "", "smoke", 0, "smoke", r, True, "smoke")
        record(out, "smoke", row)
        print(json.dumps({k: v for k, v in row.items() if k != "per_step"}, indent=2))
        print("final_text:", r.final_text[:200])
        probe = [
            {"role": "system", "content": SYSTEM},
            nonce_msg(),
            {"role": "user", "content": "Reply with OK only."},
        ]
        for i in (1, 2):
            call = chat(url, model, probe, 512)
            print(
                f"probe{i}:",
                json.dumps({k: v for k, v in call.items() if k != "message"}),
            )
    finally:
        shutil.rmtree(ws, ignore_errors=True)


def load(out: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(out.glob("*/results.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                break
    return rows


def _cost(row: dict[str, Any]) -> float:
    return float(row["miss"] + HIT_PRICE * row["cached"])


def summarize(out: Path) -> None:
    """Print the result tables: per arm and grade, paired vs fresh, and the step profile."""
    rows = [r for r in load(out) if r["lane"] != "smoke"]
    print(
        f"recorded runs: {len(rows)}; spent prompt+completion: "
        f"{sum(r['prompt'] + r['completion'] for r in rows):,} tokens"
    )
    seeds = [r for r in rows if r["kind"] == "seed"]
    print("\n## Seeds")
    for r in seeds:
        print(
            f"- {r['lane']}: ok={r['ok']} why={r['why']} steps={r['steps']} "
            f"tools={r['tools']} cost={_cost(r):,.0f} report_words={r.get('report_words')}"
        )
    cells: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in rows:
        if r["kind"] == "followup" and not r["aborted"]:
            cells.setdefault((r["grade"], r["arm"]), []).append(r)
    aborted = [r for r in rows if r["kind"] == "followup" and r["aborted"]]
    print(
        f"\n## By grade and arm (aborted runs excluded: {len(aborted)}; "
        f"cost = miss + {HIT_PRICE} x hit)\n"
    )
    print("| grade | arm | n | ok | cost | miss | hit | output | steps | tools | wall s |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for grade in GRADES:
        for arm in ARMS:
            got = cells.get((grade, arm), [])
            if not got:
                continue
            n = len(got)
            print(
                f"| {grade} | {arm} | {n} | {sum(r['ok'] for r in got)}/{n} "
                f"| {sum(_cost(r) for r in got) / n:,.0f} "
                f"| {sum(r['miss'] for r in got) / n:,.0f} "
                f"| {sum(r['cached'] for r in got) / n:,.0f} "
                f"| {sum(r['completion'] for r in got) / n:,.0f} "
                f"| {sum(r['steps'] for r in got) / n:.1f} "
                f"| {sum(r['tools'] for r in got) / n:.1f} "
                f"| {sum(r['wall_s'] for r in got) / n:.0f} |"
            )
    runs = {
        (r["lane"], r["grade"], r["rep"], r["arm"]): r
        for r in rows
        if r["kind"] == "followup" and not r["aborted"]
    }
    print("\n## Paired against fresh (cost ratio over complete pairs)\n")
    print("| grade | arm | pairs | ok arm / fresh | cost ratio | steps delta | wall delta s |")
    print("|---|---|---:|---:|---:|---:|---:|")
    for grade in GRADES:
        for arm in ("raw", "transcript"):
            pairs = [
                (r, runs[(r["lane"], grade, r["rep"], "fresh")])
                for (lane_, g, rep, a), r in runs.items()
                if g == grade and a == arm and (lane_, g, rep, "fresh") in runs
            ]
            if not pairs:
                continue
            fresh_cost = sum(_cost(f) for _, f in pairs)
            print(
                f"| {grade} | {arm} | {len(pairs)} "
                f"| {sum(a['ok'] for a, _ in pairs)} / {sum(f['ok'] for _, f in pairs)} "
                f"| {(sum(_cost(a) for a, _ in pairs) / max(1.0, fresh_cost)):.2f} "
                f"| {sum(a['steps'] - f['steps'] for a, f in pairs) / len(pairs):+.1f} "
                f"| {sum(a['wall_s'] - f['wall_s'] for a, f in pairs) / len(pairs):+.0f} |"
            )
    print("\n## Step profile per arm (means over non-aborted follow-up runs)\n")
    print("| arm | n | mean steps | step-1 cost | later-step cost/run | later cached share |")
    print("|---|---:|---:|---:|---:|---:|")
    for arm in ARMS:
        got = [r for r in rows if r["kind"] == "followup" and r["arm"] == arm and not r["aborted"]]
        if not got:
            continue
        first = [r["per_step"][0] for r in got if r["per_step"]]
        later = [sum(_cost(s) for s in r["per_step"][1:]) for r in got if len(r["per_step"]) > 1]
        share = [s["cached"] / s["prompt"] for r in got for s in r["per_step"][1:] if s["prompt"]]
        print(
            f"| {arm} | {len(got)} | {sum(r['steps'] for r in got) / len(got):.1f} "
            f"| {sum(_cost(s) for s in first) / max(1, len(first)):,.0f} "
            f"| {sum(later) / max(1, len(later)):,.0f} "
            f"| {sum(share) / max(1, len(share)):.2f} |"
        )
    for r in aborted:
        print(f"- aborted: {r['lane']} {r['grade']} {r['arm']} r{r['rep']}: {r['aborted']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lane", action="append", choices=[lane.name for lane in lanes()])
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("scripts/session_experiment/out786/toolmission"),
    )
    parser.add_argument("--url", default=URL)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--reps", type=int, default=2)
    parser.add_argument(
        "--cap",
        type=int,
        default=CAP,
        help="stop when prompt+completion tokens over all recorded runs in --out would pass this",
    )
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--summarize", action="store_true")
    args = parser.parse_args()
    if args.summarize:
        summarize(args.out)
        return
    if args.smoke:
        args.out.mkdir(parents=True, exist_ok=True)
        smoke(args.out, args.url, args.model)
        return
    if not args.lane:
        sys.exit("give --lane (repeatable), or --smoke / --summarize")
    args.out.mkdir(parents=True, exist_ok=True)
    for name in args.lane:
        run_lane(
            next(lane for lane in lanes() if lane.name == name),
            args.out.resolve(),
            args.url,
            args.model,
            args.reps,
            args.cap,
        )
        total = spent(args.out.resolve())
        print(f"[{name}] lane done; spent {total:,} of {args.cap:,}", flush=True)


if __name__ == "__main__":
    main()
