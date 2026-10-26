"""Run the Missions meeting-brief acceptance flow against an isolated PPMA server.

The script uses the real owner request API, waits for Core/Runtime to settle, captures the
committed ledger and dispatch records, and validates a Missions trace exported by the integrated
Host/Missions observer. No database rows are seeded directly. See
``docs/plans/missions-acceptance-use-case.md`` for the trace JSON schema and manual procedure.
"""
# ruff: noqa: RUF001  (the fixture request text is intentionally Chinese)

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT / "tests" / "fixtures" / "missions" / "meeting-brief-history.json"
REQUEST = (
    "现在请根据星桥项目已经记录的历史，委派一个执行任务，生成本地文件 meeting-brief.md。"
    "内容包括当前地点、已完成事项、待办事项和来源引用。完成后保存文件。不要联系任何人，"
    "不要修改项目实际进度。"
)
POLL_SECONDS = 2.0


class AcceptanceError(RuntimeError):
    """An acceptance precondition or assertion failed."""


class Api:
    """Small stdlib-only client for PPMA's authenticated local and v0 routes."""

    def __init__(self, base_url: str, token: str, space: str, timeout: float) -> None:
        self.base_url = base_url.rstrip("/")
        self.space = urllib.parse.quote(space, safe="")
        self.timeout = timeout
        self.headers = {"Authorization": f"Bearer {token}"}

    def request(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = dict(self.headers)
        if data is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise AcceptanceError(f"{method} {path} returned HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise AcceptanceError(f"{method} {path} failed: {exc}") from exc
        if not raw:
            return None
        return json.loads(raw)

    def local(self, path: str, body: Any = None) -> Any:
        return self.request("POST" if body is not None else "GET", path, body)

    def v0(self, path: str) -> Any:
        return self.request("GET", f"/v0/spaces/{self.space}/{path}")

    def send_request(self, text: str) -> dict[str, Any]:
        return cast(dict[str, Any], self.local("/_local/requests", {"text": text}))

    def settle(self) -> dict[str, Any]:
        return cast(
            dict[str, Any], self.local("/_local/settle?space=me", {"timeout": self.timeout})
        )


def dump(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def wait_until(label: str, timeout: float, predicate: Any) -> Any:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(POLL_SECONDS)
    raise AcceptanceError(f"timed out waiting for {label}; last observation: {last!r}")


PRESENTATION_COMPLETION_FORMS = (
    "已经完成演示稿",
    "演示稿已经完成",
    "演示稿已完成",
    "已完成演示稿",
)


def assert_history_memory(api: Api, output: Path, filename: str) -> dict[str, Any]:
    views: dict[str, Any] = {}
    for view in ("about_me", "internal", "project:starbridge"):
        try:
            views[view] = api.v0(f"memory/views/{urllib.parse.quote(view, safe=':')}")
        except AcceptanceError as exc:
            if "HTTP 404" not in str(exc):
                raise
    dump(output / filename, views)
    rendered = json.dumps(views, ensure_ascii=False).casefold().replace(" ", "")

    def squashed(term: str) -> str:
        return term.casefold().replace(" ", "")

    # Each group is a set of acceptable all-of phrases. Lin's completion needs a positive
    # predicate next to the subject: bare ``完成`` also occurs inside Zhou's ``未完成``.
    # The old room must be paired with a supersession marker — naming B is not proof that the
    # correction landed. The Lin forms include H3's own ``林已经完成演示稿``.
    required_groups: dict[str, tuple[tuple[str, ...], ...]] = {
        "current C room": (("C 会议室",), ("C会议室",)),
        "old B room superseded": (
            ("B 会议室", "已被替代"),
            ("B 会议室", "已替代"),
            ("已从 B 会议室", "改为 C 会议室"),
            ("B 会议室", "已改为 C 会议室"),
        ),
        "Lin's presentation complete": tuple(
            ("林", form) for form in PRESENTATION_COMPLETION_FORMS
        ),
        "Zhou's data check pending": (("周", "数据核对", "未完成"),),
    }
    missing = [
        name
        for name, alternatives in required_groups.items()
        if not any(all(squashed(term) in rendered for term in terms) for terms in alternatives)
    ]
    if missing:
        raise AcceptanceError(
            "Core memory does not expose the expected history facts: " + ", ".join(missing)
        )
    return views


def validate_trace(path: Path, dispatch_id: str, output: Path) -> dict[str, Any]:
    if not path.is_file():
        raise AcceptanceError(
            "Missions lifecycle trace is missing. Host/Missions integration must export the "
            "documented trace JSON before this run can pass."
        )
    trace = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    dump(output / "missions-trace.json", trace)
    if trace.get("dispatch_id") != dispatch_id:
        raise AcceptanceError("Missions trace dispatch_id does not match the Core dispatch")
    stages = trace.get("stages", [])
    names = [row.get("stage") for row in stages]
    required = [
        "host_committed_control",
        "missions_proxy_received",
        "task_manager_accepted",
        "executor_started",
        "harness_completed",
        "result_staged",
        "core_accepted_result",
        "executor_released",
        "workspace_reclaimed",
    ]
    cursor = 0
    for name in names:
        if cursor < len(required) and name == required[cursor]:
            cursor += 1
    if cursor != len(required):
        raise AcceptanceError(f"Missions trace is missing ordered stages: {required[cursor:]}")
    if not trace.get("attempt_id") or not trace.get("task_id"):
        raise AcceptanceError("Missions trace must include task_id and attempt_id")
    if trace.get("artifact", {}).get("path") != "meeting-brief.md":
        raise AcceptanceError("Missions trace does not identify meeting-brief.md")
    artifact_text = trace.get("artifact", {}).get("content", "")
    normalized = "".join(artifact_text.split()).translate(str.maketrans("", "", ":：*`_"))
    for label, alternatives in {
        "current room C": (("C会议室",),),
        "completed presentation": tuple((form,) for form in PRESENTATION_COMPLETION_FORMS),
        "pending data check": (
            ("周数据核对未完成",),
            ("周的数据核对尚未完成",),
            ("周的数据核对未完成",),
            ("周数据核对尚未完成",),
        ),
    }.items():
        if not any(all(term in normalized for term in terms) for terms in alternatives):
            raise AcceptanceError(f"meeting-brief.md is missing expected content: {label}")
    history_ids = {
        row["request_id"]
        for row in json.loads((output / "history-map.json").read_text(encoding="utf-8"))
    }
    cited_ids = set(trace.get("artifact", {}).get("source_event_ids", []))
    if not history_ids.intersection(cited_ids):
        raise AcceptanceError("meeting-brief.md cites none of the imported history events")
    if trace.get("artifact", {}).get("exists_after_workspace_cleanup") is not True:
        raise AcceptanceError("official artifact did not survive workspace cleanup")
    if trace.get("workspace", {}).get("reclaimed") is not True:
        raise AcceptanceError("Missions workspace was not reclaimed")
    return trace


def run(args: argparse.Namespace) -> Path:
    token = args.owner_token or os.environ.get("PPMA_OWNER_TOKEN")
    if not token:
        raise AcceptanceError("set PPMA_OWNER_TOKEN or pass --owner-token")
    args.output.mkdir(parents=True, exist_ok=True)
    if (args.output / "report.json").exists():
        raise AcceptanceError("output directory already contains an acceptance report")
    api = Api(args.base_url, token, args.space, args.timeout)
    history = json.loads(HISTORY.read_text(encoding="utf-8"))
    record: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "base_url": args.base_url,
        "space": args.space,
        "history": [],
    }
    try:
        initial = api.local("/_local/ledger?space=me&limit=10000")
        if initial.get("entries"):
            raise AcceptanceError("target space is not empty; use a clean isolated data directory")
        for item in history:
            receipt = api.send_request(item["text"])
            record["history"].append({"key": item["key"], "request_id": receipt["id"]})
            api.settle()
        dump(args.output / "history-map.json", record["history"])
        assert_history_memory(api, args.output, "memory-before-dispatch.json")
        before_ids = {
            row.get("dispatch_id")
            for row in api.v0("dispatches").get("dispatches", [])
            if row.get("dispatch_id")
        }

        task_receipt = api.send_request(REQUEST)
        record["task_request_id"] = task_receipt["id"]
        api.settle()
        dispatch_list = wait_until(
            "a newly committed dispatch",
            args.timeout,
            lambda: [
                row
                for row in api.v0("dispatches").get("dispatches", [])
                if row.get("dispatch_id") not in before_ids
            ],
        )
        if not isinstance(dispatch_list, list):
            raise AcceptanceError("dispatches response has an unexpected shape")
        # Require exactly one new dispatch and committed ledger evidence on the isolated server.
        # This guard is not a substitute for the observer's causal boundary trace.
        current = api.local("/_local/ledger?space=me&limit=10000").get("entries", [])
        dump(args.output / "ledger.json", current)
        dispatch_ids = {row.get("dispatch_id") for row in dispatch_list if row.get("dispatch_id")}
        ledger_text = json.dumps(current, ensure_ascii=False)
        candidates = [item for item in dispatch_ids - before_ids if item and item in ledger_text]
        if len(candidates) != 1:
            raise AcceptanceError("expected exactly one new committed dispatch for this task")
        dispatch_id = candidates[-1]
        record["dispatch_id"] = dispatch_id

        def terminal_dispatch() -> Any:
            view = api.v0(f"dispatches/{dispatch_id}")
            return view if view.get("status") in {"completed", "failed", "cancelled"} else None

        terminal = wait_until(
            "dispatch completion",
            args.timeout,
            terminal_dispatch,
        )
        dump(args.output / "dispatch.json", terminal)
        if terminal.get("status") != "completed":
            raise AcceptanceError(
                f"dispatch ended in {terminal.get('status')!r}, expected completed"
            )
        trace = validate_trace(args.mission_trace, dispatch_id, args.output)
        record["task_id"] = trace["task_id"]
        record["attempt_id"] = trace["attempt_id"]

        post_memory = api.send_request("星桥会议简报生成了吗？周的数据核对还有什么状态？")
        record["post_run_query_id"] = post_memory["id"]
        api.settle()
        after = api.local("/_local/ledger?space=me&limit=10000")
        dump(args.output / "ledger-final.json", after)
        assert_history_memory(api, args.output, "memory-after-followup.json")
        final_dispatches = api.v0("dispatches").get("dispatches", [])
        if len(final_dispatches) != len(dispatch_list):
            raise AcceptanceError("follow-up memory question created an unexpected new dispatch")
        record["finished_at"] = datetime.now(UTC).isoformat()
        record["result"] = "passed"
        dump(args.output / "report.json", record)
        return Path(args.output) / "report.json"
    except Exception as exc:
        record["finished_at"] = datetime.now(UTC).isoformat()
        record["result"] = "blocked" if "trace is missing" in str(exc) else "failed"
        record["error"] = str(exc)
        try:
            record["ledger_on_failure"] = api.local("/_local/ledger?space=me&limit=10000")
            record["status_on_failure"] = api.local("/_local/status?space=me")
        except Exception as capture_error:
            record["diagnostic_capture_error"] = str(capture_error)
        dump(args.output / "report.json", record)
        raise


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--base-url", default="http://127.0.0.1:8765")
    result.add_argument("--space", default="me", choices=("me",))
    result.add_argument("--owner-token")
    result.add_argument("--timeout", type=float, default=300)
    result.add_argument("--output", type=Path, required=True)
    result.add_argument("--mission-trace", type=Path, required=True)
    result.add_argument(
        "--start-server",
        action="store_true",
        help="start an isolated `ppma serve` process; requires --data-dir",
    )
    result.add_argument("--data-dir", type=Path)
    result.add_argument("--port", type=int, default=8765)
    result.add_argument("--agent", help="optional PPMA serve --agent selection")
    return result


def main() -> int:
    args = parser().parse_args()
    server: subprocess.Popen[bytes] | None = None
    log_file = None
    try:
        if args.output.exists() and any(args.output.iterdir()):
            raise AcceptanceError("--output must be a new or empty directory")
        args.output.mkdir(parents=True, exist_ok=True)
        if args.start_server:
            if args.data_dir is None:
                raise AcceptanceError("--start-server requires --data-dir")
            if args.data_dir.exists() and any(args.data_dir.iterdir()):
                raise AcceptanceError("--data-dir must be empty for an isolated acceptance run")
            args.data_dir.mkdir(parents=True, exist_ok=True)
            args.base_url = f"http://127.0.0.1:{args.port}"
            log_file = (args.output / "server.log").open("w", encoding="utf-8")
            command = [
                sys.executable,
                "-m",
                "ppma.cli",
                "serve",
                "--data-dir",
                str(args.data_dir.resolve()),
                "--host",
                "127.0.0.1",
                "--port",
                str(args.port),
                "--auth",
                "dev",
            ]
            if args.agent:
                command.extend(["--agent", args.agent])
            server = subprocess.Popen(command, cwd=ROOT, stdout=log_file, stderr=subprocess.STDOUT)
            token = args.owner_token or os.environ.get("PPMA_OWNER_TOKEN") or "missions-acceptance"
            args.owner_token = token
            api = Api(args.base_url, token, args.space, min(args.timeout, 10))

            def server_ready() -> Any:
                if server is None or server.poll() is not None:
                    raise AcceptanceError("PPMA server exited during startup")
                try:
                    return api.local("/_local/status?space=me")
                except AcceptanceError:
                    return None

            wait_until("isolated PPMA server readiness", min(args.timeout, 120), server_ready)
        report = run(args)
    except Exception as exc:
        print(f"Missions acceptance failed: {exc}", file=sys.stderr)
        print(f"Diagnostic report: {args.output / 'report.json'}", file=sys.stderr)
        return 1
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
        if log_file is not None:
            log_file.close()
    print(f"Missions acceptance passed: {report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
