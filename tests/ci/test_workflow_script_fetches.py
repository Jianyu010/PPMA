"""Every workflow that fetches main's scripts fetches what those scripts import (#2168).

A job fetches main's code through the contents API, one file per `curl`, and runs an entry point
from it. A module the entry point imports at load time but the list omits fails the job with
``ImportError`` before it starts, which is how the Nightly's `tag` job broke when `ci_release`
grew ``ci_release_evidence``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.ci import script_imports
from tests.ci.script_imports import script_closure

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def fetch_lists() -> list[tuple[str, set[str]]]:
    """Scripts fetched per job, including single-file downloads and split-line shell loops."""
    lists = []
    for workflow in sorted((*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml"))):
        # Normalize explicit CRLF and lone CR for checkouts on different platforms.
        text = (
            workflow.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
        )
        # The workflows are job-scoped: a file fetched by another job is not available here.
        # A valid YAML jobs header may have a comment/spacing and job keys may use
        # more than two spaces. Never silently skip a workflow that fetches scripts.
        header = re.search(r"(?m)^jobs[ \t]*:[ \t]*(?:#.*)?$", text)
        if header is None:
            message = f"{workflow.name}: unrecognized jobs header"
            assert "contents/scripts/" not in text, message
            continue
        body = text[header.end() :]
        first_job = re.search(r"(?m)^([ \t]+)([\w-]+):[ \t]*(?:#.*)?$", body)
        if first_job is None:
            assert "contents/scripts/" not in body, f"{workflow.name}: no jobs parsed"
            continue
        indent = re.escape(first_job.group(1))
        jobs = list(re.finditer(rf"(?m)^{indent}([\w-]+):[ \t]*(?:#.*)?$", body))
        for index, job in enumerate(jobs):
            section = body[job.end() : jobs[index + 1].start() if index + 1 < len(jobs) else None]
            # Join shell backslash continuations but keep real newlines before do.
            # Comment-only YAML/shell lines are not executable downloads (OpenCode F5).
            shell = re.sub(r"\\\n[ \t]*", " ", section)
            shell = "\n".join(
                line for line in shell.splitlines() if not line.lstrip().startswith("#")
            )
            listed: set[str] = set()
            for loop in re.finditer(
                r"\bfor\s+\w+\s+in[ \t]+([^;\n]+)(?:;[ \t]*\n?[ \t]*|\n[ \t]*;?[ \t]*)do\b",
                shell,
            ):
                for entry in loop.group(1).split():
                    entry = entry.strip("'\"")
                    # An unresolved array/glob/variable in a script-fetch loop must not
                    # silently make its imports appear complete (OpenCode F7).
                    if any(char in entry for char in "$*([{"):
                        if (
                            "contents/scripts/" in shell and "curl" in shell[loop.end() :]
                        ):
                            raise AssertionError(
                                f"{workflow.name}:{job.group(1)}: dynamic script-fetch loop"
                            )
                        continue
                    if entry.endswith(".py"):
                        listed.add(Path(entry).stem)
            # Match the module name in actual curl commands, including URLs built from
            # a shell BASE variable, not only literal contents/scripts paths (F6).
            # Ignore non-executable comments and non-curl prose (F5).
            if "contents/scripts/" in shell:
                for line in shell.splitlines():
                    if re.search(r"\bcurl(?:\s|$)", line):
                        listed.update(
                            Path(match.group(1)).stem
                            for match in re.finditer(
                                r"(?<![\w/])([A-Za-z_]\w*\.py)\?ref=", line
                            )
                        )
            if listed:
                lists.append((f"{workflow.name}:{job.group(1)}", listed))
    return lists


def test_every_fetch_list_covers_the_imports_of_what_it_downloads() -> None:
    lists = fetch_lists()
    assert lists, "no fetch list matched: the workflows changed shape"
    for workflow, listed in lists:
        needed = set().union(*(script_closure(name) for name in listed))
        assert needed <= listed, (
            f"{workflow} fetches {sorted(listed)} but the scripts import "
            f"{sorted(needed - listed)}: fetch them too"
        )


def test_nightly_e2e_fetch_loops_are_not_skipped() -> None:
    nightly = [listed for workflow, listed in fetch_lists() if workflow.startswith("nightly.yml:")]
    assert any({"ci_api", "ci_e2e_closure", "ci_e2e_nightly"} <= listed for listed in nightly)
    assert any({"ci_live_app_e2e", "ci_obsidian_e2e_probe"} <= listed for listed in nightly)


def test_class_body_import_is_in_load_time_closure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "entry.py").write_text(
        "class Config:\n    from scripts import helper\n", encoding="utf-8"
    )
    (tmp_path / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    monkeypatch.setattr(script_imports, "SCRIPTS", tmp_path)
    assert script_closure("entry") == {"entry", "helper"}


def test_nightly_single_file_fetches_are_covered() -> None:
    nightly = [listed for job, listed in fetch_lists() if job.startswith("nightly.yml:")]
    fetched = set().union(*nightly)
    assert {
        "ci_nightly_watchdog",
        "ci_nightly_stage",
        "ci_nightly",
        "ci_nightly_findings",
        "ci_bisect",
    } <= fetched


def test_split_line_loop_and_single_file_are_discovered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflow_dir = tmp_path / "workflows"
    workflow_dir.mkdir()
    (workflow_dir / "example.yaml").write_text(
        "jobs:\n"
        "  loop:\n"
        "    steps:\n"
        "      - run: |\n"
        "          for file in alpha.py beta.py\n"
        "          do\n"
        "            curl https://api.github.com/contents/scripts/$file?ref=$REF\n"
        "          done\n"
        "  split_semicolon:\n"
        "    steps:\n"
        "      - run: |\n"
        "          for file in gamma.py delta.py;\n"
        "          do\n"
        "            curl https://api.github.com/contents/scripts/$file?ref=$REF\n"
        "          done\n"
        "  single:\n"
        "    steps:\n"
        "      - run: |\n"
        '          curl -o "$script" '
        "https://api.github.com/contents/scripts/entry.py?ref=$REF\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("tests.ci.test_workflow_script_fetches.WORKFLOWS", workflow_dir)
    assert ("example.yaml:loop", {"alpha", "beta"}) in fetch_lists()
    assert ("example.yaml:split_semicolon", {"gamma", "delta"}) in fetch_lists()
    assert ("example.yaml:single", {"entry"}) in fetch_lists()


def test_single_file_missing_import_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "entry.py").write_text("from scripts import helper\n", encoding="utf-8")
    (scripts / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "example.yml").write_text(
        "jobs:\n  check:\n    steps:\n      - run: |\n"
        '          curl -o "$script" '
        "https://api.github.com/contents/scripts/entry.py?ref=$REF\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(script_imports, "SCRIPTS", scripts)
    monkeypatch.setattr("tests.ci.test_workflow_script_fetches.WORKFLOWS", workflows)
    with pytest.raises(AssertionError, match="helper"):
        test_every_fetch_list_covers_the_imports_of_what_it_downloads()


def test_commented_jobs_header_and_four_space_indentation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "example.yml").write_text(
        "jobs : # trusted jobs\n"
        "    fetch:\n"
        "        steps:\n"
        "          - run: |\n"
        "              for file in alpha.py beta.py;\n"
        "              do\n"
        "                curl https://api.github.com/contents/scripts/$file?ref=$REF\n"
        "              done\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("tests.ci.test_workflow_script_fetches.WORKFLOWS", workflows)
    assert ("example.yml:fetch", {"alpha", "beta"}) in fetch_lists()


def test_unrecognized_jobs_header_with_script_download_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "example.yml").write_text(
        "jobs:\n  # no job is defined\n  # contents/scripts/ci_nightly.py?ref=main\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("tests.ci.test_workflow_script_fetches.WORKFLOWS", workflows)
    with pytest.raises(AssertionError, match="no jobs parsed"):
        fetch_lists()


def test_commented_out_fetch_does_not_satisfy_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "entry.py").write_text("from scripts import helper\n", encoding="utf-8")
    (scripts / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "example.yml").write_text(
        "jobs:\n  check:\n    steps:\n      - run: |\n"
        "          curl https://api.github.com/contents/scripts/entry.py?ref=$REF\n"
        "          # curl https://api.github.com/contents/scripts/helper.py?ref=$REF\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(script_imports, "SCRIPTS", scripts)
    monkeypatch.setattr("tests.ci.test_workflow_script_fetches.WORKFLOWS", workflows)
    with pytest.raises(AssertionError, match="helper"):
        test_every_fetch_list_covers_the_imports_of_what_it_downloads()


def test_quoted_loop_entries_and_variable_built_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "example.yml").write_text(
        "jobs:\n"
        "  quoted:\n    steps:\n      - run: |\n"
        "          for f in \"alpha.py\" 'beta.py'; do\n"
        "            curl https://api.github.com/contents/scripts/$f?ref=$REF\n"
        "          done\n"
        "  variable:\n    steps:\n      - run: |\n"
        "          BASE=https://api.github.com/contents/scripts\n"
        '          curl "$BASE/entry.py?ref=$REF" -o "$script"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("tests.ci.test_workflow_script_fetches.WORKFLOWS", workflows)
    assert ("example.yml:quoted", {"alpha", "beta"}) in fetch_lists()
    assert ("example.yml:variable", {"entry"}) in fetch_lists()


def test_unexpanded_script_loop_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "example.yml").write_text(
        "jobs:\n  check:\n    steps:\n      - run: |\n"
        "          for f in $FILES; do\n"
        "            curl https://api.github.com/contents/scripts/$f?ref=$REF\n"
        "          done\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("tests.ci.test_workflow_script_fetches.WORKFLOWS", workflows)
    with pytest.raises(AssertionError, match="dynamic script-fetch loop"):
        fetch_lists()


def test_crlf_workflow_fetches_are_parsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "example.yml").write_bytes(
        b"jobs:\r\n  check:\r\n    steps:\r\n      - run: |\r\n"
        b"          for f in alpha.py beta.py;\r\n          do\r\n"
        b"            curl https://api.github.com/contents/scripts/$f?ref=$REF\r\n"
        b"          done\r\n"
    )
    monkeypatch.setattr("tests.ci.test_workflow_script_fetches.WORKFLOWS", workflows)
    assert ("example.yml:check", {"alpha", "beta"}) in fetch_lists()
