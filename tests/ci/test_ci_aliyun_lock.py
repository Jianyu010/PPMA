"""A mirror changes transport only, never package identity or hashes."""

import subprocess
from pathlib import Path

import pytest

from scripts import ci_aliyun_lock
from scripts.ci_aliyun_lock import mapped_lock


def test_rewrites_only_pypi_registry_and_artifact_urls() -> None:
    original = """source = { registry = "https://pypi.org/simple" }
wheel = { url = "https://files.pythonhosted.org/packages/ab/pkg.whl", hash = "sha256:abc" }
other = { url = "https://example.org/packages/other.whl", hash = "sha256:def" }
"""
    result = mapped_lock(original)
    assert 'registry = "https://mirrors.aliyun.com/pypi/simple/"' in result
    assert 'url = "https://mirrors.aliyun.com/pypi/packages/ab/pkg.whl"' in result
    assert 'hash = "sha256:abc"' in result
    assert 'url = "https://example.org/packages/other.whl"' in result
    assert 'hash = "sha256:def"' in result


def test_failed_lock_check_does_not_change_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    lock = tmp_path / "uv.lock"
    lock.write_text('source = { registry = "https://pypi.org/simple" }\n', encoding="utf-8")
    original = lock.read_bytes()
    env_file = tmp_path / "env"
    monkeypatch.setenv("GITHUB_ENV", str(env_file))

    def fail(*args: object, **kwargs: object) -> None:
        raise subprocess.CalledProcessError(1, "uv")

    monkeypatch.setattr("scripts.ci_aliyun_lock.subprocess.run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        ci_aliyun_lock.main()
    assert lock.read_bytes() == original
    assert not env_file.exists()
