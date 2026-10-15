"""Execute the actual locked scanner on safe, unsafe and unparseable production packages."""

from pathlib import Path

import pytest

from scripts.security_gate import SOURCES, scan


def sources(root: Path) -> None:
    for source in SOURCES:
        directory = root / source
        directory.mkdir(parents=True)
        (directory / "example.py").write_text("value = 1\n", encoding="utf-8")


def test_safe_production_packages_pass(tmp_path: Path) -> None:
    sources(tmp_path)
    assert scan(tmp_path) == 0


@pytest.mark.parametrize("source", SOURCES)
def test_unsafe_code_in_any_distribution_blocks(tmp_path: Path, source: str) -> None:
    sources(tmp_path)
    (tmp_path / source / "example.py").write_text("eval(input())\n", encoding="utf-8")
    assert scan(tmp_path) == 1


def test_parse_errors_fail_even_when_bandit_does_not_report_a_finding(tmp_path: Path) -> None:
    sources(tmp_path)
    (tmp_path / "src/example.py").write_text("def broken(:\n", encoding="utf-8")
    assert scan(tmp_path) == 1


def test_missing_package_is_not_a_green_scan(tmp_path: Path) -> None:
    assert scan(tmp_path) == 1


def test_unavailable_scanner_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sources(tmp_path)

    def unavailable(*args: object, **kwargs: object) -> None:
        raise OSError("scanner unavailable")

    monkeypatch.setattr("scripts.security_gate.subprocess.run", unavailable)
    assert scan(tmp_path) == 1


@pytest.mark.parametrize(
    "url", ["file:///tmp/private", "ftp://example.com/data", "data:text/plain,x"]
)
def test_llm_transport_rejects_non_http_schemes(url: str) -> None:
    from ppma.hyper_agent.adapters.models.llm import LLMError, post_json

    with pytest.raises(LLMError, match="http or https"):
        post_json(url, {}, {}, 1)


def test_bare_nosec_cannot_hide_finding(tmp_path: Path) -> None:
    sources(tmp_path)
    (tmp_path / "src/example.py").write_text("eval(input())  # nosec\n")
    assert scan(tmp_path) == 1


def test_qualified_nosec_remains_explicit_and_auditable(tmp_path: Path) -> None:
    sources(tmp_path)
    (tmp_path / "src/example.py").write_text("value = 1  # nosec B310\n")
    assert scan(tmp_path) == 0
