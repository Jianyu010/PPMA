"""Build a self-contained, searchable quality dashboard from measured repository evidence."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from scripts.quality_evidence import source_identity

OUT = Path(".data/ci")


def display(value: float | None, unit: str = "%") -> str:
    """Missing evidence is N/A, not zero and not green."""
    return "N/A" if value is None else f"{value:.2f}{unit}"


def render(ut: dict[str, Any], issues: dict[str, Any] | None) -> tuple[str, str]:
    """Use separate UT floors, targets and issue cohorts, with explicit provenance."""
    rows = []
    for module in ut["modules"]:
        issue = issues["modules"].get(module["module"], {}) if issues else {}
        rows.append(
            [
                module["module"],
                display(module["line_pct"]),
                display(module["branch_pct"]),
                f"{module['line_floor']:.1f} / {module['branch_floor']:.1f}%",
                "N/A"
                if module["line_pct"] is None
                else ("达到" if module["target_met"] else "待补齐"),
                str(issue.get("completed_count", "N/A")),
                display(issue.get("cycle_p50_hours"), "h"),
                display(issue.get("cycle_p90_hours"), "h"),
                str(issue.get("open_count", "N/A")),
                display(issue.get("open_age_p90_hours"), "h"),
            ]
        )
    columns = [
        "模块",
        "UT 行",
        "UT 分支",
        "当前底线 行/支",
        "90/85%目标",
        "30天完成数",
        "闭环P50",
        "闭环P90",
        "未关闭",
        "账龄P90",
    ]
    if issues:
        issue_note = (
            f"Issue采集 {issues['as_of']}, 近{issues['window_days']}天完成关闭。"
            f"全仓去重Issue {issues['unique_issue_count']}, "
            f"未归属 {len(issues['modules']['unassigned']['issues'])}。"
        )
    else:
        issue_note = "Issue数据未采集。普通PR门禁保持离线, 闭环时长显示N/A。"
    source = ut["source"]
    provenance = (
        f"UT base SHA {source['sha']}, dirty={source['worktree_dirty']}, "
        f"source digest {source['source_sha256']}"
    )
    rules = [
        "UT仅执行ci/quality-modules.toml明确列出的隔离测试, 完整模块源代码作分母。"
        "API系统回环、真实SQLite集成、场景及live均不进入UT计数。",
        "各模块分别执行已测底线, 任何退步失败。90%行/85%分支是目标, 未达项显式列为待补齐。"
        "新增模块必须登记归属和测试。无可执行语句/分支为N/A。",
        "闭环时间=创建至最新completed关闭, 含等待时间。重开Issue只计当前账龄。"
        "not_planned及未知关闭原因不进入完成时长, 无样本为N/A。",
        "模块归属来自module:<id>标签或已审阅映射。多模块Issue可在多行出现, "
        "不能累加行计数作为全仓数。闭环时长是流程观察项, 不阻断单个PR。",
        "UT结果不能替代make check、S1/S2、受保护live验收或平台Ruleset。",
    ]
    md = "# PPMA 模块质量看板\n\n" + provenance + "\n\n" + issue_note + "\n\n"
    md += "| " + " | ".join(columns) + " |\n|" + "---|" * len(columns) + "\n"
    md += "".join("| " + " | ".join(row) + " |\n" for row in rows)
    md += "\n" + "\n\n".join(rules) + "\n"
    escape = html.escape
    heads = "".join(f"<th>{escape(c)}</th>" for c in columns)
    body = "".join("<tr>" + "".join(f"<td>{escape(c)}</td>" for c in row) + "</tr>" for row in rows)
    page = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PPMA 模块质量看板</title><style>
body{font:15px/1.6 system-ui,sans-serif;background:#f5f7fb;color:#122540;margin:36px}
h1{font-size:30px}p{max-width:1200px;overflow-wrap:anywhere}input{padding:10px;width:270px}
table{border-collapse:collapse;background:white;width:100%;margin-top:20px;
font-variant-numeric:tabular-nums}
th,td{padding:12px;text-align:left;border-bottom:1px solid #d9e2ef}
th{background:#122540;color:white}
tr:nth-child(even){background:#edf2f9}.table{overflow:auto}small{color:#5b6a7e}
</style><h1>PPMA 模块质量看板</h1>"""
    page += f"<p>{escape(provenance)}</p><p>{escape(issue_note)}</p>"
    page += f"<p>UT底线检查: {'通过' if ut['passed'] else '失败 / 证据不足'}</p>"
    page += '<input id="filter" placeholder="筛选模块" aria-label="筛选模块">'
    page += (
        f'<div class="table"><table><thead><tr>{heads}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )
    page += "<h2>口径与边界</h2>" + "".join(f"<p>{escape(rule)}</p>" for rule in rules)
    page += """<script>document.getElementById('filter').addEventListener('input',e=>{
document.querySelectorAll('tbody tr').forEach(r=>{
r.hidden=!r.cells[0].textContent.toLowerCase().includes(e.target.value.toLowerCase())})});</script>
</html>"""
    return page, md


def main() -> int:
    """Reject stale UT evidence; absence of online issue data is explicitly visible."""
    for filename in ("dashboard.html", "dashboard.md"):
        (OUT / filename).unlink(missing_ok=True)
    try:
        ut = json.loads((OUT / "module-ut.json").read_text(encoding="utf-8"))
        if ut["source"] != source_identity():
            raise ValueError("unit evidence does not match the current source")
        path = OUT / "issue-metrics.json"
        issues = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        page, md = render(ut, issues)
        (OUT / "dashboard.html").write_text(page, encoding="utf-8")
        (OUT / "dashboard.md").write_text(md, encoding="utf-8")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(f"DASHBOARD_FAILED: {type(exc).__name__}")
        return 1
    return 0 if ut["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
