"""The nightly status summary of AGENTS.md §2 (scripts/ci_status_summary.py, #731)."""

from __future__ import annotations

import base64
import io
import json
import urllib.error
from datetime import date
from email.message import Message
from typing import Any

import pytest

from scripts.ci_gate import GitHub
from scripts.ci_status_summary import (
    BRANCH,
    ENTRIES,
    LOG,
    SUMMARY_LABEL,
    Repo,
    file_entry,
    fold,
    main,
    model_summary,
    open_pr,
    pending,
    summary_entry,
    titles,
)

DAY = date(2026, 10, 19)


def agents(*entries: str) -> str:
    body = "\n\n".join(entries)
    top = "# AGENTS.md\n\n## 1. What\n\nText.\n\n## 2. Status (keep updated)\n\nIntro."
    return f"{top}\n\n{body}\n\n## 3. Read\n\nMore.\n"


def entry(day: str, title: str, more: str = "") -> str:
    text = f"- {day} — **{title}**: body line one\n  body line two."
    return f"{text} {more}" if more else text


def summary(day: str, text: str = "old summary.") -> str:
    return f"- {day} — **{SUMMARY_LABEL}** (1 change, in `{LOG}`): {text}"


def status(text: str) -> str:
    return text.split("## 2. ")[1].split("## 3. ")[0]


def test_pending_lists_dated_entries_that_no_summary_holds() -> None:
    text = agents(
        entry("2026-10-18", "A (#1)"),
        summary("2026-10-17"),
        "- Undated note.",
        entry("2026-10-16", "B (#2)"),
    )
    assert [e.split("**")[1] for e in pending(text)] == ["A (#1)", "B (#2)"]
    assert [e.split("**")[1] for e in pending(text, "2026-10-16")] == ["B (#2)"]


def test_fold_puts_one_summary_on_top_and_moves_the_entries_verbatim() -> None:
    a = entry("2026-10-18", "A (#1)")
    b = entry("2026-10-17", "B (#2)")
    text = agents(a, "- Undated note.", b, summary("2026-10-16"))
    result = fold(text, None, DAY, "Two things happened.")
    section = status(result.agents)
    assert result.folded == 2
    new = section.index(f"- 2026-10-19 — **{SUMMARY_LABEL}** (2 changes")
    assert section.index("Undated") < new < section.index("- 2026-10-16 — **Since")
    assert "A (#1)" not in section
    assert "B (#2)" not in section
    assert "- 2026-10-16 — **Since" in section
    assert result.log.index(b) < result.log.index(a)  # oldest first
    assert result.log.startswith("# Status log\n")
    assert result.agents.endswith("## 3. Read\n\nMore.\n")
    assert "\n\n\n" not in result.agents


def test_fold_keeps_the_newest_summaries() -> None:
    old = [summary(f"2026-10-{d:02d}", f"summary {d}.") for d in range(12, 0, -1)]
    text = agents(entry("2026-10-18", "New (#9)"), *old)
    section = status(fold(text, None, DAY, "New.", keep=10).agents)
    assert section.count(f"**{SUMMARY_LABEL}**") == 10
    assert "summary 12." in section
    assert "summary 4." in section
    assert "summary 3." not in section
    assert "summary 1." not in section


def test_trimmed_summaries_move_to_the_log() -> None:
    old = [summary(f"2026-10-{d:02d}", f"summary {d}.") for d in range(12, 0, -1)]
    text = agents(entry("2026-10-18", "New (#9)"), *old)
    result = fold(text, None, DAY, "New.", keep=10)
    section = status(result.agents)
    for d in range(1, 4):
        assert f"summary {d}." not in section
        assert f"summary {d}." in result.log  # trimmed, not deleted
    assert result.log.index("summary 1.") < result.log.index("summary 2.")


def test_fold_adds_to_the_log_in_date_order() -> None:
    first = fold(agents(entry("2026-10-15", "Early (#1)")), None, DAY, "One.")
    later = fold(
        agents(entry("2026-10-18", "Late (#3)"), entry("2026-10-14", "Earliest (#2)")),
        first.log,
        DAY,
        "Two.",
    )
    order = [line.split("**")[1] for line in later.log.splitlines() if line.startswith("- ")]
    assert order == ["Earliest (#2)", "Early (#1)", "Late (#3)"]


def test_fold_with_nothing_pending_changes_nothing() -> None:
    text = agents(summary("2026-10-18"), "- Undated note.")
    result = fold(text, "log", DAY, "unused")
    assert (result.agents, result.log, result.folded) == (text, "log", 0)


def test_summary_entry_wraps_at_the_file_width() -> None:
    lines = summary_entry(DAY, "word " * 80, ["a", "b", "c"])
    assert lines[0].startswith(f"- 2026-10-19 — **{SUMMARY_LABEL}** (3 changes")
    assert all(len(line) <= 100 for line in lines)
    assert all(line.startswith("  ") for line in lines[1:])


def test_titles_lists_the_bold_titles() -> None:
    assert (
        titles([entry("2026-10-18", "A (#1)"), entry("2026-10-18", "B (#2)")]) == "A (#1); B (#2)."
    )


def test_model_failure_falls_back_to_titles(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: Any, **__: Any) -> Any:
        raise urllib.error.URLError("down")

    monkeypatch.setattr("urllib.request.urlopen", refuse)
    summarize = model_summary("http://127.0.0.1:9/v1", "m", None)
    assert summarize([entry("2026-10-18", "A (#1)")]) == "A (#1)."


def test_model_answer_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def answer(request: Any, timeout: float) -> Any:
        seen["body"] = json.loads(request.data)
        reply = {"choices": [{"message": {"content": " A changed (#1). "}}]}
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr("urllib.request.urlopen", answer)
    summarize = model_summary("http://gw/v1", "model-x", "key")
    assert summarize([entry("2026-10-18", "A (#1)")]) == "A changed (#1)."
    assert seen["body"]["model"] == "model-x"
    assert "A (#1)" in seen["body"]["messages"][0]["content"]


class FakeGitHub(GitHub):
    """Canned main head and files; records every write."""

    def __init__(self, files: dict[str, str], pulls: list[dict[str, Any]] | None = None) -> None:
        super().__init__("Jianyu010/PPMA", "token")
        self.contents = files
        self.large: set[str] = set()
        self.pulls = pulls or []
        self.writes: list[tuple[str, str, Any]] = []

    def encoded(self, name: str) -> dict[str, str]:
        return {
            "content": base64.b64encode(self.contents[name].encode()).decode(),
            "encoding": "base64",
        }

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method != "GET":
            self.writes.append((method, path, body))
            if method == "PATCH" and path.startswith("/git/refs/heads/"):
                raise urllib.error.HTTPError(path, 422, "no ref", Message(), io.BytesIO(b""))
            if path in ("/git/blobs", "/git/trees", "/git/commits"):
                return {"sha": f"new-{path.rsplit('/', 1)[1]}"}
            if path == "/pulls":
                return {"number": 900}
            return {}
        if path == "/git/ref/heads/main":
            return {"object": {"sha": "head"}}
        if path == "/git/commits/head":
            return {"tree": {"sha": "tree"}}
        if path.startswith("/contents/"):
            name = path.removeprefix("/contents/").split("?ref=")[0]
            inside = [key for key in self.contents if key.startswith(f"{name}/")]
            if inside:  # a directory listing
                return [{"name": key.rsplit("/", 1)[1], "type": "file"} for key in inside]
            if name not in self.contents:
                raise urllib.error.HTTPError(path, 404, "missing", Message(), io.BytesIO(b""))
            if name in self.large:  # past 1 MiB: no content, only the blob's sha
                return {"content": "", "encoding": "none", "sha": f"blob-{name}"}
            return self.encoded(name)
        if path.startswith("/git/blobs/blob-"):
            return self.encoded(path.removeprefix("/git/blobs/blob-"))
        if path.startswith("/pulls?"):
            return self.pulls
        raise AssertionError(path)


def deleted(gh: FakeGitHub) -> list[str]:
    trees = [body["tree"] for method, path, body in gh.writes if path == "/git/trees"]
    return [item["path"] for tree in trees for item in tree if item["sha"] is None]


def written(gh: FakeGitHub) -> list[str]:
    return [body["content"] for method, path, body in gh.writes if path == "/git/blobs"]


def test_open_pr_commits_both_files_and_opens_the_pr() -> None:
    gh = FakeGitHub({"AGENTS.md": agents(entry("2026-10-18", "A (#1)"))})
    out = open_pr(Repo(gh), DAY, lambda entries: "Summed.")
    assert out == "pr: #900 folds 1 entries"
    agents_md, log = written(gh)
    assert "Summed." in agents_md
    assert "A (#1)" in log
    assert ("POST", "/git/refs", {"ref": f"refs/heads/{BRANCH}", "sha": "new-commits"}) in gh.writes
    pull = next(body for method, path, body in gh.writes if path == "/pulls")
    assert pull["head"] == BRANCH
    assert "Part of #731" in pull["body"]


def test_open_pr_updates_an_open_pr() -> None:
    mine = {"number": 7, "head": {"ref": BRANCH, "repo": {"full_name": "Jianyu010/PPMA"}}}
    gh = FakeGitHub({"AGENTS.md": agents(entry("2026-10-18", "A (#1)"))}, [mine])
    assert open_pr(Repo(gh), DAY, lambda e: "S.") == "pr: #7 folds 1 entries (updated)"
    assert any(m == "PATCH" and p == "/pulls/7" for m, p, _ in gh.writes)


def test_open_pr_with_nothing_to_fold_closes_a_stale_pr() -> None:
    mine = {"number": 7, "head": {"ref": BRANCH, "repo": {"full_name": "Jianyu010/PPMA"}}}
    gh = FakeGitHub({"AGENTS.md": agents(summary("2026-10-18"))}, [mine])
    assert open_pr(Repo(gh), DAY, lambda e: "unused") == "pr: nothing to fold; closed #7"
    assert gh.writes == [("PATCH", "/pulls/7", {"state": "closed"})]


def test_a_log_past_the_contents_limit_is_read_from_its_blob() -> None:
    """The contents API sends no content past 1 MiB; the log must not be read as empty."""
    log = "# Status log\n\nIntro.\n\n" + entry("2026-10-01", "Kept (#5)") + "\n"
    gh = FakeGitHub({"AGENTS.md": agents(entry("2026-10-18", "A (#1)")), LOG: log})
    gh.large.add(LOG)
    open_pr(Repo(gh), DAY, lambda e: "S.")
    new_log = written(gh)[1]
    assert "Kept (#5)" in new_log
    assert "A (#1)" in new_log


def test_main_reports_network_and_config_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert main(["pr"]) == 1
    assert "::error::pr: KeyError" in capsys.readouterr().err


def test_the_summary_takes_the_newest_folded_entry_date() -> None:
    """The nightly runs after midnight: its own date would be the next day's."""
    text = agents(entry("2026-10-17", "A (#1)"), entry("2026-10-18", "B (#2)"))
    section = status(fold(text, None, None, "S.").agents)
    assert f"- 2026-10-18 — **{SUMMARY_LABEL}**" in section


def test_entry_files_are_pending_after_the_section_entries() -> None:
    """One file per entry (#809): parallel PRs never edit the same lines of AGENTS.md."""
    files = {
        "2026-10-19-b.md": entry("2026-10-19", "File B (#4)") + "\n",
        "2026-10-18-a.md": entry("2026-10-18", "File A (#3)"),
        "README.md": "- Not an entry.",
    }
    text = agents(entry("2026-10-17", "Listed (#1)"))
    titled = [e.split("**")[1] for e in pending(text, files=files)]
    assert titled == ["Listed (#1)", "File A (#3)", "File B (#4)"]
    assert [e.split("**")[1] for e in pending(text, "2026-10-18", files)] == ["File A (#3)"]


def test_an_undated_entry_file_takes_its_name_s_date() -> None:
    lines = file_entry("2026-10-19-x.md", "**X (#5)**: one\ntwo\n")
    assert lines == ["- 2026-10-19 — **X (#5)**: one", "  two"]


def test_an_undated_entry_file_keeps_its_indentation() -> None:
    lines = file_entry("2026-10-19-x.md", "**X (#5)**: one\n  - nested\n\n      code\n")
    assert lines == ["- 2026-10-19 — **X (#5)**: one", "    - nested", "", "        code"]


def test_a_blank_entry_file_is_neither_folded_nor_deleted() -> None:
    files = {"2026-10-19-empty.md": " \n\n", "2026-10-18-a.md": entry("2026-10-18", "A (#3)")}
    text = agents(summary("2026-10-16"))
    assert [e.split("**")[1] for e in pending(text, files=files)] == ["A (#3)"]
    result = fold(text, None, DAY, "One.", files=files)
    assert result.removed == ("2026-10-18-a.md",)
    assert "- 2026-10-19 — \n" not in result.log
    assert fold(text, None, DAY, "unused", files={"2026-10-19-empty.md": ""}).folded == 0


def test_fold_moves_entry_files_to_the_log_and_names_them() -> None:
    files = {"2026-10-18-a.md": entry("2026-10-18", "File A (#3)")}
    text = agents(entry("2026-10-17", "Listed (#1)"), summary("2026-10-16"))
    result = fold(text, None, None, "Both.", files=files)
    section = status(result.agents)
    assert result.folded == 2
    assert result.removed == ("2026-10-18-a.md",)
    assert f"- 2026-10-18 — **{SUMMARY_LABEL}** (2 changes" in section
    assert "File A (#3)" not in section
    assert result.log.index("Listed (#1)") < result.log.index("File A (#3)")


def test_fold_with_only_entry_files_folds_them() -> None:
    text = agents(summary("2026-10-16"))
    result = fold(text, None, DAY, "One.", files={"2026-10-18-a.md": entry("2026-10-18", "A (#3)")})
    assert result.folded == 1
    assert "A (#3)" in result.log


def test_open_pr_folds_entry_files_and_deletes_them() -> None:
    name = f"{ENTRIES}/2026-10-18-a.md"
    gh = FakeGitHub(
        {
            "AGENTS.md": agents(summary("2026-10-16")),
            name: entry("2026-10-18", "File A (#3)"),
            f"{ENTRIES}/README.md": "How to write an entry.",
        }
    )
    assert open_pr(Repo(gh), DAY, lambda e: "S.") == "pr: #900 folds 1 entries"
    assert "File A (#3)" in written(gh)[1]
    assert deleted(gh) == [name]


def test_local_folds_and_deletes_entry_files(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / ENTRIES
    folder.mkdir(parents=True)
    (folder / "2026-10-18-a.md").write_text(entry("2026-10-18", "File A (#3)"), encoding="utf-8")
    (folder / "README.md").write_text("How to write an entry.", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(agents(summary("2026-10-16")), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(["local", "--text", "S."]) == 0
    assert [p.name for p in folder.iterdir()] == ["README.md"]
    assert "File A (#3)" in (tmp_path / LOG).read_text(encoding="utf-8")
    assert f"**{SUMMARY_LABEL}** (1 change," in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")


def test_an_entry_file_with_no_real_date_is_left_in_place() -> None:
    files = {
        "2026-13-45-bad-name.md": "**Bad (#6)**: undated text.",
        "2026-10-18-bad-text.md": "- 2026-10-99 — **Bad (#7)**: wrong date.",
        "2026-10-18-a.md": entry("2026-10-18", "A (#3)"),
    }
    result = fold(agents(summary("2026-10-16")), None, None, "One.", files=files)
    assert result.removed == ("2026-10-18-a.md",)
    assert "Bad" not in result.log


def test_a_section_entry_with_no_real_date_stays_in_place() -> None:
    bad = entry("2026-10-99", "Bad (#8)")
    text = agents(bad, entry("2026-10-18", "A (#3)"), summary("2026-10-16"))
    result = fold(text, None, None, "One.")
    assert result.folded == 1
    assert "Bad (#8)" in status(result.agents)
    assert "Bad (#8)" not in result.log


def test_text_below_an_entry_stays_in_the_section() -> None:
    """An entry placed above the intro takes only its indented lines along (#880)."""
    text = agents(
        "- 2026-10-19 — **Above the intro (#812)**: one long line.\n\n\n",
        "Every change worth knowing gets a status entry:\nsee docs/status/README.md.",
        entry("2026-10-19", "Below (#792)"),
        summary("2026-10-18"),
    )
    result = fold(text, None, None, "S.")
    section = status(result.agents)
    assert "Every change worth knowing gets a status entry:\nsee docs/status/README.md." in section
    assert "Every change" not in result.log
    assert "Above the intro (#812)" in result.log
    assert section.index("Every change") < section.index(f"**{SUMMARY_LABEL}** (2 changes")
    assert "\n\n\n" not in result.agents


def test_a_back_dated_entry_never_dates_the_summary_before_the_newest() -> None:
    old = [summary(f"2026-10-{d:02d}", f"summary {d}.") for d in range(18, 8, -1)]
    text = agents(entry("2026-10-02", "Late (#7)"), *old)
    section = status(fold(text, None, None, "Late one.").agents)
    assert section.count(f"**{SUMMARY_LABEL}**") == 10
    assert f"- 2026-10-18 — **{SUMMARY_LABEL}** (1 change" in section
    assert section.index("Late one.") < section.index("summary 18.")
    assert "summary 9." not in section


def test_a_summary_with_no_real_date_does_not_stop_the_fold() -> None:
    text = agents(entry("2026-10-18", "A (#1)"), summary("2026-13-05"))
    section = status(fold(text, None, None, "S.").agents)
    assert f"- 2026-10-18 — **{SUMMARY_LABEL}** (1 change" in section


def test_the_first_summary_goes_where_the_first_entry_was() -> None:
    text = agents(entry("2026-10-18", "A (#1)"), "A note below the entries.")
    section = status(fold(text, None, None, "S.").agents)
    assert section.index(f"**{SUMMARY_LABEL}**") < section.index("A note below")


def test_a_bullet_keeps_its_second_paragraph() -> None:
    two = "- 2026-10-18 — **Two paragraphs (#3)**: first.\n\n  Second paragraph."
    text = agents(two, "A note.", summary("2026-10-17"))
    result = fold(text, None, None, "S.")
    assert "Second paragraph." not in status(result.agents)
    assert two in result.log
    assert "A note." in status(result.agents)


def test_text_and_a_following_bullet_get_a_blank_line_between() -> None:
    text = agents(entry("2026-10-18", "A (#1)"), "A note.\n" + summary("2026-10-17"))
    section = status(fold(text, None, None, "S.").agents)
    assert "A note.\n\n- 2026-10-18 — **Since" in section


def test_text_around_a_folded_bullet_stays_two_paragraphs() -> None:
    text = agents(
        "Intro one.\n" + entry("2026-10-18", "A (#1)") + "\nIntro two.", summary("2026-10-17")
    )
    section = status(fold(text, None, None, "S.").agents)
    assert "Intro one.\n\nIntro two." in section


def test_heading_entry_file_is_one_dated_bullet() -> None:
    """A file that opens with `# <date> — title` folds as one bullet, not a heading in a bullet."""
    item = file_entry("2026-10-19-x.md", "# 2026-10-19 — Re-reading (#560)\n\n- detail\n")
    assert item[0] == "- 2026-10-19 — Re-reading (#560)"


def test_titles_keeps_a_title_that_wraps() -> None:
    """The fallback summary names an entry whose bold title wraps onto a second line."""
    assert titles(["- 2026-10-19 — **First part\n  second part (#1)**: text"]) == (
        "First part second part (#1)."
    )


@pytest.mark.parametrize("sep", ["\u2013", "-", ":", "—"])
def test_heading_separator_forms(sep: str) -> None:
    """Any common separator after the heading's date is stripped, so the date is not doubled."""
    item = file_entry("2026-10-19-x.md", f"# 2026-10-19 {sep} Title (#1)\n")
    assert item[0] == "- 2026-10-19 — Title (#1)"


def test_titles_does_not_span_a_blank_line() -> None:
    """A stray `**` does not pair with a bold span in a later paragraph."""
    entry = "- 2026-10-19 — **Open title\n\n  text with **emphasis** here"
    assert "text with" not in titles([entry])
