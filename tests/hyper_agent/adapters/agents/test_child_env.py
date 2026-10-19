"""Tests for ``child_env`` in ``ppma.hyper_agent.adapters.agents._subprocess`` (#581).

A CLI agent (``claude``, ``codex``, ``opencode``) uses only a proxy its environment names; it does
not read the macOS system proxy. PPMA.app started from the Dock gets launchd's environment, which
names none, so on a network that needs the proxy every ask failed with ``403 Request not
allowed``. ``child_env`` fills the proxy from the system settings when the environment has none.
"""

from ppma.hyper_agent.adapters.agents._subprocess import SystemProxies, child_env

SYSTEM = SystemProxies(
    http="http://127.0.0.1:7897",
    https="http://127.0.0.1:7897",
    exceptions=("192.168.0.0/16", "*.local", "<local>"),
)


def _system() -> SystemProxies:
    return SYSTEM


def _none() -> SystemProxies:
    return SystemProxies()


def test_the_system_proxy_fills_an_environment_that_names_none() -> None:
    env = child_env({"PATH": "/usr/bin", "CLAUDECODE": "1"}, system_proxies=_system)
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:7897"
    assert env["HTTP_PROXY"] == "http://127.0.0.1:7897"
    no_proxy = env["NO_PROXY"].split(",")
    assert {"localhost", "127.0.0.1", "::1", "192.168.0.0/16", "*.local"} <= set(no_proxy)
    assert "<local>" not in no_proxy
    assert "CLAUDECODE" not in env  # still scrubbed
    assert env["PATH"] == "/usr/bin"


def test_a_proxy_named_in_the_environment_is_kept_as_it_is() -> None:
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "ALL_PROXY", "all_proxy"):
        environ = {"PATH": "/usr/bin", name: "http://owner:1"}
        assert child_env(environ, system_proxies=_system) == environ


def test_an_owner_no_proxy_is_kept() -> None:
    env = child_env({"no_proxy": "example.org"}, system_proxies=_system)
    assert env["no_proxy"] == "example.org"
    assert "NO_PROXY" not in env


def test_no_system_proxy_adds_nothing() -> None:
    assert child_env({"PATH": "/usr/bin"}, system_proxies=_none) == {"PATH": "/usr/bin"}


def test_one_scheme_alone_is_used_for_both() -> None:
    only_http = SystemProxies(http="http://p:1")
    env = child_env({}, system_proxies=lambda: only_http)
    assert env["HTTPS_PROXY"] == env["HTTP_PROXY"] == "http://p:1"
