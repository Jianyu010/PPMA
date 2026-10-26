"""Offline Git & GitHub repository browsing: authenticated, bounded and fail-closed."""

import base64

import httpx
import pytest

from ppma_code.github import GitHub, GitHubError
from ppma_code.manifest import MANIFEST
from ppma_code.tools import Tools
from ppma_contracts.manifest import ToolEffect


def fixture_file(content: bytes, *, path: str = "docs/arch.md") -> dict[str, object]:
    return {
        "type": "file",
        "path": path,
        "size": len(content),
        "sha": "blobsha",
        "encoding": "base64",
        "content": base64.b64encode(content).decode("ascii"),
    }


@pytest.mark.anyio
async def test_authorized_private_directory_and_file_read_windows() -> None:
    """Directory listing and line-window source reads use only the user-token GitHub API."""
    requests: list[httpx.Request] = []

    def reply(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "GET"
        assert request.url.host == "api.github.com"
        assert request.headers["Authorization"] == "Bearer private-token"
        if request.url.path == "/repos/org/private/contents":
            return httpx.Response(
                200,
                json=[
                    {"name": "docs", "path": "docs", "type": "dir", "sha": "d", "size": 0},
                    {"name": "src", "path": "src", "type": "dir", "sha": "s", "size": 0},
                ],
            )
        assert request.url.path == "/repos/org/private/contents/docs/arch.md"
        assert request.url.params["ref"] == "feature/windows"
        return httpx.Response(200, json=fixture_file("one\ntwo\n三\n".encode()))

    gh = GitHub("private-token", transport=httpx.MockTransport(reply))
    try:
        tools = Tools(gh)
        state, directory = await tools.run(
            "list_repository_files", {"repo": "org/private", "limit": 1}
        )
        assert state == "executed"
        assert [item["name"] for item in directory["entries"]] == ["docs"]
        assert directory["next_offset"] == 1
        assert directory["incomplete"] is False
        state, page = await tools.run("list_repository_files", {"repo": "org/private", "offset": 1})
        assert state == "executed"
        assert [item["name"] for item in page["entries"]] == ["src"]
        assert page["next_offset"] is None
        state, file = await tools.run(
            "read_repository_file",
            {
                "repo": "org/private",
                "path": "docs/arch.md",
                "ref": "feature/windows",
                "start_line": 2,
                "max_lines": 1,
            },
        )
        assert (state, file["content"], file["total_lines"]) == ("executed", "two\n", 3)
        assert (file["next_line"], file["truncated"], file["sha"]) == (3, True, "blobsha")
        assert len(requests) == 3
    finally:
        await gh.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "bad",
    [
        {"repo": "o/r", "path": "../secrets"},
        {"repo": "o/r", "path": "a//b"},
        {"repo": "o/r", "path": "/etc/passwd"},
        {"repo": "o/r", "path": "a/./b"},
        {"repo": "o/r", "path": "a/%2e%2e/b"},
        {"repo": "o/r", "path": "a\\b"},
        {"repo": "o/r", "path": "a?ref=evil"},
        {"repo": "../r", "path": "a.py"},
        {"repo": "o/r", "path": ""},
        {"repo": "o/r", "path": "a.py", "start_line": 0},
        {"repo": "o/r", "path": "a.py", "start_column": 0},
        {"repo": "o/r", "path": "a.py", "max_lines": 201},
        {"repo": "o/r", "path": "a.py", "offset": 1},
        {"repo": "o/r", "path": "a.py", "limit": 2},
        {"repo": "o/r", "path": "x" * 1025},
        {"repo": "o/r", "path": "a.py", "ref": "bad\nref"},
    ],
)
async def test_invalid_file_request_never_reaches_github(bad: dict[str, object]) -> None:
    requests: list[httpx.Request] = []

    def reply(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    gh = GitHub("private-token", transport=httpx.MockTransport(reply))
    try:
        state, reason = await Tools(gh).run("read_repository_file", bad)
        assert state == "rejected", reason
        assert requests == []
    finally:
        await gh.aclose()


@pytest.mark.anyio
async def test_invalid_directory_bounds_are_rejected_without_network() -> None:
    def no_request(_request: httpx.Request) -> httpx.Response:
        pytest.fail("Invalid input reached GitHub")

    gh = GitHub("token", transport=httpx.MockTransport(no_request))
    try:
        for args in (
            {"repo": "o/r", "path": "../x"},
            {"repo": "o/r", "limit": 101},
            {"repo": "o/r", "offset": 1000},
        ):
            state, _ = await Tools(gh).run("list_repository_files", args)
            assert state == "rejected"
    finally:
        await gh.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        {"type": "symlink", "size": 1, "encoding": "base64", "content": "YQ=="},
        {**fixture_file(b"x"), "size": 1024 * 1024 + 1},
        {**fixture_file(b"x"), "content": "%%%"},
        fixture_file(b"zero\x00"),
        fixture_file(b"\xff\xfe"),
        {"type": "file", "size": 1, "encoding": "none", "content": None},
    ],
)
async def test_non_text_or_unsupported_source_fails_closed(body: dict[str, object]) -> None:
    gh = GitHub(
        "token", transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=body))
    )
    try:
        with pytest.raises(GitHubError):
            await Tools(gh).run("read_repository_file", {"repo": "o/r", "path": "x"})
    finally:
        await gh.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("status", [401, 403, 404, 500, 302])
async def test_github_failures_are_not_empty_files(status: int) -> None:
    gh = GitHub(
        "token",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                status, json={"message": "private"}, headers={"Location": "https://example.com/"}
            )
        ),
    )
    try:
        with pytest.raises(GitHubError) as error:
            await Tools(gh).run("read_repository_file", {"repo": "o/r", "path": "secret.py"})
        assert error.value.status == status
        assert "private" not in str(error.value)
    finally:
        await gh.aclose()


@pytest.mark.anyio
async def test_directory_at_github_cap_reports_incomplete() -> None:
    raw = [
        {"name": str(i), "path": str(i), "type": "file", "sha": str(i), "size": 0}
        for i in range(1000)
    ]
    gh = GitHub(
        "token", transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=raw))
    )
    try:
        state, data = await Tools(gh).run(
            "list_repository_files", {"repo": "o/r", "offset": 900, "limit": 100}
        )
        assert state == "executed"
        assert data["count"] == 100
        assert data["incomplete"] is True
        assert data["next_offset"] is None
    finally:
        await gh.aclose()


@pytest.mark.anyio
async def test_large_text_file_is_paginated_without_losing_lines() -> None:
    body = fixture_file(("line\n" * 400).encode())
    gh = GitHub(
        "token", transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=body))
    )
    try:
        tools = Tools(gh)
        state, first = await tools.run(
            "read_repository_file", {"repo": "o/r", "path": "x", "max_lines": 200}
        )
        assert state == "executed"
        assert first["end_line"] == 200
        assert first["next_line"] == 201
        state, second = await tools.run(
            "read_repository_file",
            {"repo": "o/r", "path": "x", "start_line": 201, "max_lines": 200},
        )
        assert state == "executed"
        assert second["content"] == "line\n" * 200
        assert second["next_line"] is None
    finally:
        await gh.aclose()


@pytest.mark.anyio
async def test_long_source_line_paginated_with_column_cursor_without_loss() -> None:
    original = "header\n" + "a" * 32001 + "\ntail\n"
    gh = GitHub(
        "token",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json=fixture_file(original.encode()))
        ),
    )
    try:
        tools = Tools(gh)
        parts: list[str] = []
        line, column = 1, 1
        for _ in range(8):
            state, page = await tools.run(
                "read_repository_file",
                {
                    "repo": "o/r",
                    "path": "long.py",
                    "start_line": line,
                    "start_column": column,
                    "max_lines": 200,
                },
            )
            assert state == "executed"
            assert 0 < len(page["content"]) <= 16000
            parts.append(page["content"])
            nxt_line, nxt_column = page["next_line"], page["next_column"]
            if nxt_line is None:
                assert nxt_column is None
                assert page["truncated"] is False
                break
            assert nxt_line > line or (nxt_line == line and nxt_column > column)
            assert page["truncated"] is True
            line, column = nxt_line, nxt_column
        else:
            pytest.fail("Source cursor did not terminate")
        assert "".join(parts) == original
    finally:
        await gh.aclose()


@pytest.mark.anyio
async def test_empty_file_has_coherent_zero_line_window() -> None:
    gh = GitHub(
        "token",
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=fixture_file(b""))),
    )
    try:
        state, page = await Tools(gh).run(
            "read_repository_file", {"repo": "o/r", "path": "empty.py"}
        )
        assert state == "executed"
        assert page["content"] == ""
        assert (page["start_line"], page["end_line"], page["total_lines"]) == (0, 0, 0)
        assert (page["start_column"], page["end_column"]) == (0, 0)
        assert (page["next_line"], page["next_column"]) == (None, None)
        assert page["truncated"] is False
    finally:
        await gh.aclose()


@pytest.mark.anyio
async def test_start_column_beyond_source_line_is_an_error() -> None:
    gh = GitHub(
        "token",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json=fixture_file(b"one\n"))
        ),
    )
    try:
        with pytest.raises(GitHubError, match="start_column"):
            await Tools(gh).run(
                "read_repository_file", {"repo": "o/r", "path": "x", "start_column": 200}
            )
    finally:
        await gh.aclose()


@pytest.mark.anyio
async def test_newest_first_page_redirect_fails_closed() -> None:
    calls: list[httpx.Request] = []

    def redirect(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(302, headers={"Location": "https://example.com/leak"})

    gh = GitHub("token", transport=httpx.MockTransport(redirect))
    try:
        with pytest.raises(GitHubError) as error:
            await gh.newest("/repos/o/r/issues", 2)
        assert error.value.status == 302
        assert len(calls) == 1
        assert calls[0].url.host == "api.github.com"
    finally:
        await gh.aclose()


def test_manifest_exposes_read_only_file_tools() -> None:
    by_name = {tool.name: tool for tool in MANIFEST.tools}
    for name in ("code.list_repository_files", "code.read_repository_file"):
        tool = by_name[name]
        assert tool.effect == ToolEffect.NONE
        assert tool.default_threshold == 0.0
        assert tool.input_schema["required"] == (
            ["repo", "path"] if name.endswith("read_repository_file") else ["repo"]
        )
        if name.endswith("read_repository_file"):
            assert tool.input_schema["properties"]["path"]["minLength"] == 1
            assert tool.input_schema["properties"]["start_column"]["minimum"] == 1
