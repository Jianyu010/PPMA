"""Report-only bilingual /app/ request-box checks and deliberate broken-route negative.

Every run starts a new isolated fake backend through gui_browser.main. This
module does not certify release gates or call real model providers.
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from tests.scenarios import gui_browser
from tests.scenarios.schema import Case, _read_yaml

_CASE = Path(__file__).parent / "gui-controls/cases/web-request-box/case.yaml"
_LANGUAGES = ("en", "zh")


def _write_report(output_dir: Path, report: dict[str, Any]) -> None:
    """Publish a complete report atomically; incomplete runs have no PASS artifact."""
    with NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix=".report-",
        suffix=".tmp",
        dir=output_dir,
        delete=False,
    ) as handle:
        temp_path = Path(handle.name)
        try:
            json.dump(report, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp_path, output_dir / "report.json")
    finally:
        temp_path.unlink(missing_ok=True)


def _ledger_failure_prefixes(case: Path) -> tuple[str, ...]:
    """Build expected ledger failures from the *validated* selected case."""
    validated = Case.model_validate(_read_yaml(case))
    return tuple(
        f"ledger {spec['kind']}/{spec['type']}:"
        for item in validated.predicates
        if isinstance((spec := item.get("ledger")), dict)
        and isinstance(spec.get("kind"), str)
        and isinstance(spec.get("type"), str)
    )


def _proof_ok(
    evidence: Any,
    exit_code: int,
    *,
    broken: bool,
    language: str,
    ledger_failure_prefixes: tuple[str, ...],
) -> bool:
    """Never confuse a broken-run FAIL with an ordinary passing scenario."""
    if not isinstance(evidence, dict) or evidence.get("language") != language:
        return False
    if broken:
        hits = evidence.get("denied_request_count")
        error = evidence.get("error", "")
        return (
            exit_code == 1
            and evidence.get("status") == "FAIL"
            and isinstance(hits, int)
            and not isinstance(hits, bool)
            and hits > 0
            and isinstance(error, str)
            and any(prefix in error for prefix in ledger_failure_prefixes)
        )
    cursor = evidence.get("ledger_after")
    return (
        exit_code == 0
        and evidence.get("status") == "PASS"
        and isinstance(cursor, int)
        and not isinstance(cursor, bool)
        and cursor >= 0
    )


def run_report(
    case: Path,
    output_dir: Path,
    *,
    chromium: str | None = None,
    driver: Callable[[list[str]], int] | None = None,
) -> dict[str, Any]:
    """Run EN/ZH positive and intentionally broken fake-browser cases separately."""
    output_dir.mkdir(parents=True, exist_ok=True)
    # Never reuse a prior PASS after cancellation or an unexpected exception.
    (output_dir / "report.json").unlink(missing_ok=True)
    invoke = driver if driver is not None else gui_browser.main
    # A malformed or unsupported case can never produce a valid negative proof.
    try:
        ledger_prefixes = _ledger_failure_prefixes(case)
        if not ledger_prefixes:
            raise ValueError("GUI report requires at least one ledger predicate")
    except (OSError, ValueError) as exc:
        invalid_report: dict[str, Any] = {
            "status": "FAIL",
            "report_only": True,
            "release_evidence": False,
            "case": str(case),
            "checks": [],
            "error": f"{type(exc).__name__}: {exc}",
        }
        _write_report(output_dir, invalid_report)
        return invalid_report
    rows: list[dict[str, Any]] = []
    for language in _LANGUAGES:
        for broken in (False, True):
            label = "broken-route" if broken else "normal"
            slot = output_dir / language / label
            slot.mkdir(parents=True, exist_ok=True)
            # A stale successful artifact cannot stand in for the current invocation.
            (slot / "result.json").unlink(missing_ok=True)
            argv = [
                "--spawn-fake",
                "--case",
                str(case),
                "--out",
                str(slot),
                "--language",
                language,
            ]
            if chromium is not None:
                argv.extend(("--chromium", chromium))
            if broken:
                argv.append("--deny-request-route")
            exit_code = -1
            evidence: Any = None
            try:
                # Inner CLI prints its own result; only the aggregate report
                # belongs on the outer CLI's machine-readable stdout.
                with redirect_stdout(StringIO()):
                    exit_code = invoke(argv)
                evidence = json.loads((slot / "result.json").read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError) as exc:
                evidence = {"status": "FAIL", "error": f"{type(exc).__name__}: {exc}"}
            rows.append(
                {
                    "language": language,
                    "mode": label,
                    "expect": "FAIL" if broken else "PASS",
                    "observed": evidence.get("status") if isinstance(evidence, dict) else None,
                    "verified": _proof_ok(
                        evidence,
                        exit_code,
                        broken=broken,
                        language=language,
                        ledger_failure_prefixes=ledger_prefixes,
                    ),
                    "result": str(slot / "result.json"),
                }
            )
    report = {
        "status": "PASS" if all(row["verified"] for row in rows) else "FAIL",
        "report_only": True,
        "release_evidence": False,
        "head_sha": os.environ.get("GITHUB_SHA"),
        "case": str(case),
        "checks": rows,
    }
    _write_report(output_dir, report)
    return report


def main(argv: list[str] | None = None) -> int:
    """Execute report-only runs; missing Chromium, routes or artifacts always fail."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, default=_CASE)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--chromium", default=os.environ.get("PPMA_GUI_CHROMIUM"))
    args = parser.parse_args(argv)
    report = run_report(args.case, args.out, chromium=args.chromium)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
