"""Watched repositories change while the connector runs (#663): from the CLI, the pairing port or
the saved file, a new one is sensed from now and a removed one is no longer read."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from ppma_code import config, main
from ppma_code.repos import RepoList, folders_router
from ppma_code.sensor import Sensor

from .conftest import Repo
from .test_app import build, close


def commits(north: Any) -> list[str]:
    """The subjects of every commit PPMA was sent, live or in an import."""
    return [
        message["payload"]["subject"]
        for message in north.messages.values()
        if message["type"] == "code.commit_made"
    ]


async def linked_poll(app: Any, client: Any) -> None:
    await app.poll_once()
    await app.runtime.deliver_outbox()


def test_add_and_remove_edit_the_saved_list(tmp_path: Path) -> None:
    one, two = Repo(tmp_path / "one"), Repo(tmp_path / "two")
    data = tmp_path / "data"
    config.save_repos(data, [one.root])
    assert config.add_repo(data, two.root) == [one.root, two.root.resolve()]
    assert config.add_repo(data, two.root) == [one.root, two.root.resolve()]  # already there
    assert config.remove_repo(data, one.root) == [two.root.resolve()]
    assert config.load_repos(data) == [two.root.resolve()]


def test_only_a_git_work_tree_is_added(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    data = tmp_path / "data"
    with pytest.raises(config.RepoError, match="not a Git work tree"):
        config.add_repo(data, plain)
    with pytest.raises(config.RepoError, match="no folder"):
        config.add_repo(data, tmp_path / "missing")
    with pytest.raises(config.RepoError, match="full path"):
        config.add_repo(data, Path("relative/repo"))
    assert config.load_repos(data) == []


def test_the_last_repository_and_an_unknown_one_are_not_removed(tmp_path: Path) -> None:
    one = Repo(tmp_path / "one")
    data = tmp_path / "data"
    config.save_repos(data, [one.root])
    with pytest.raises(config.RepoError, match="not watched"):
        config.remove_repo(data, tmp_path / "other")
    with pytest.raises(config.RepoError, match="at least one"):
        config.remove_repo(data, one.root)
    assert config.load_repos(data) == [one.root]


def test_the_cli_adds_and_removes_without_retyping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    one, two = Repo(tmp_path / "one"), Repo(tmp_path / "two")
    data = tmp_path / "data"
    config.save_repos(data, [one.root])

    def run(*args: str) -> None:
        monkeypatch.setattr(sys, "argv", ["ppma-code", "--data-dir", str(data), *args])
        main.main()

    run("--add-repo", str(two.root))
    assert config.load_repos(data) == [one.root, two.root.resolve()]
    assert str(two.root.resolve()) in capsys.readouterr().out
    run("--remove-repo", str(one.root))
    assert config.load_repos(data) == [two.root.resolve()]
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(SystemExit, match="not a Git work tree"):
        run("--add-repo", str(plain))
    with pytest.raises(SystemExit):
        run("--repo", str(one.root), "--add-repo", str(two.root))
    capsys.readouterr()
    with pytest.raises(SystemExit, match="not a Git work tree"):
        run("--add-repo", str(one.root), "--add-repo", str(plain))
    assert str(one.root) in capsys.readouterr().out  # the edit before the refusal is shown
    assert config.load_repos(data) == [two.root.resolve(), one.root.resolve()]


@pytest.mark.anyio
async def test_a_repository_added_after_the_first_report_is_sensed_from_now(
    tmp_path: Path,
) -> None:
    one, two = Repo(tmp_path / "one"), Repo(tmp_path / "two")
    one.commit("one: old")
    two.commit("two: old, never reported")
    data = tmp_path / "data"
    config.save_repos(data, [one.root])
    north, client, runtime, app = build(tmp_path, repos=[one.root])
    repos = RepoList(data, app)
    await linked_poll(app, client)
    assert commits(north) == ["one: old"]

    assert await repos.add(str(two.root)) == [str(one.root), str(two.root.resolve())]
    two.commit("two: new")
    await linked_poll(app, client)
    assert commits(north) == ["one: old", "two: new"]

    assert await repos.remove(str(one.root)) == [str(two.root.resolve())]
    one.commit("one: after removal")
    await linked_poll(app, client)
    assert commits(north) == ["one: old", "two: new"]
    await close(runtime, client)


@pytest.mark.anyio
async def test_a_repository_added_before_the_first_report_joins_the_history(
    tmp_path: Path,
) -> None:
    one, two = Repo(tmp_path / "one"), Repo(tmp_path / "two")
    one.commit("one: old")
    two.commit("two: old")
    data = tmp_path / "data"
    config.save_repos(data, [one.root])
    north, client, runtime, app = build(tmp_path, repos=[one.root])
    await RepoList(data, app).add(str(two.root))
    await linked_poll(app, client)
    assert sorted(commits(north)) == ["one: old", "two: old"]
    await close(runtime, client)


@pytest.mark.anyio
async def test_a_list_edited_while_stopped_is_sensed_from_now_after_a_restart(
    tmp_path: Path,
) -> None:
    one, two = Repo(tmp_path / "one"), Repo(tmp_path / "two")
    one.commit("one: old")
    two.commit("two: old, never reported")
    north, client, runtime, app = build(tmp_path, repos=[one.root])
    await linked_poll(app, client)
    await close(runtime, client)

    # `ppma-code --add-repo` while the connector was stopped; it starts on the saved list.
    north, client, runtime, app = build(tmp_path, repos=[one.root, two.root])
    two.commit("two: new")
    await linked_poll(app, client)
    assert commits(north) == ["two: new"]
    await close(runtime, client)


@pytest.mark.anyio
async def test_the_running_connector_picks_up_a_cli_edit(tmp_path: Path) -> None:
    one, two = Repo(tmp_path / "one"), Repo(tmp_path / "two")
    two.commit("two: old, never reported")
    data = tmp_path / "data"
    config.save_repos(data, [one.root])
    north, client, runtime, app = build(tmp_path, repos=[one.root])
    repos = RepoList(data, app)
    await linked_poll(app, client)
    config.add_repo(data, two.root)
    await repos.reload()
    assert app.sensor.repos == [one.root, two.root.resolve()]
    two.commit("two: new")
    await linked_poll(app, client)
    assert commits(north) == ["two: new"]
    await close(runtime, client)


@pytest.mark.anyio
async def test_a_poll_that_overlaps_an_edit_reports_nothing_and_loses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = Repo(tmp_path / "one"), Repo(tmp_path / "two")
    two.commit("two: old, never reported")
    data = tmp_path / "data"
    config.save_repos(data, [one.root])
    north, client, runtime, app = build(tmp_path, repos=[one.root])
    repos = RepoList(data, app)
    await linked_poll(app, client)
    one.commit("one: during the edit")
    observe = Sensor.observe

    async def edited_meanwhile(self: Sensor, first: bool) -> Any:
        found = await observe(self, first)
        monkeypatch.setattr(Sensor, "observe", observe)
        await repos.add(str(two.root))
        return found

    monkeypatch.setattr(Sensor, "observe", edited_meanwhile)
    assert await app.poll_once() == 0
    await linked_poll(app, client)
    assert commits(north) == ["one: during the edit"]
    await close(runtime, client)


def _served(tmp_path: Path, app: Any) -> httpx.AsyncClient:
    def guard() -> None:
        return None

    server = FastAPI()
    server.include_router(folders_router(RepoList(tmp_path / "data", app), guard))
    return httpx.AsyncClient(transport=httpx.ASGITransport(server), base_url="http://test")


@pytest.mark.anyio
async def test_the_pairing_port_lists_adds_and_removes_folders(tmp_path: Path) -> None:
    one, two = Repo(tmp_path / "one"), Repo(tmp_path / "two")
    plain = tmp_path / "plain"
    plain.mkdir()
    config.save_repos(tmp_path / "data", [one.root])
    _, client, runtime, app = build(tmp_path, repos=[one.root])
    async with _served(tmp_path, app) as http:
        listed = (await http.get("/_ppma/folders")).json()
        assert listed == {"label": "Repositories", "folders": [str(one.root)]}
        added = await http.post("/_ppma/folders", json={"path": str(two.root)})
        assert added.status_code == 200
        assert added.json()["folders"] == [str(one.root), str(two.root.resolve())]
        refused = await http.post("/_ppma/folders", json={"path": str(plain)})
        assert refused.status_code == 422
        removed = await http.post("/_ppma/folders/remove", json={"path": str(one.root)})
        assert removed.json()["folders"] == [str(two.root.resolve())]
        assert (await http.post("/_ppma/folders/remove", json={"path": "/x"})).status_code == 404
        last = await http.post("/_ppma/folders/remove", json={"path": str(two.root.resolve())})
        assert last.status_code == 409
    assert app.sensor.repos == [two.root.resolve()]
    await close(runtime, client)


@pytest.mark.anyio
async def test_the_folders_routes_sit_behind_the_pairing_guard(tmp_path: Path) -> None:
    def guard() -> None:
        raise HTTPException(403, "Invalid pairing key")

    _, client, runtime, app = build(tmp_path, repos=[])
    server = FastAPI()
    server.include_router(folders_router(RepoList(tmp_path / "data", app), guard))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(server), base_url="http://test"
    ) as http:
        assert (await http.get("/_ppma/folders")).status_code == 403
    await close(runtime, client)


@pytest.mark.anyio
async def test_state_saved_before_roots_knows_its_repos_by_their_cursors(tmp_path: Path) -> None:
    one, two = Repo(tmp_path / "one"), Repo(tmp_path / "two")
    one.commit("one: old")
    two.commit("two: old, never reported")
    north, client, runtime, app = build(tmp_path, repos=[one.root])
    await linked_poll(app, client)
    with app.runtime.transaction() as conn:  # what a connector from before #663 saved
        raw = json.loads(
            conn.execute("SELECT value FROM code_kv WHERE key = 'sensor'").fetchone()[0]
        )
        raw.pop("roots")
        conn.execute("UPDATE code_kv SET value = ? WHERE key = 'sensor'", (json.dumps(raw),))
    await close(runtime, client)

    # Upgraded, then `--add-repo two` while it was stopped.
    north, client, runtime, app = build(tmp_path, repos=[one.root, two.root])
    one.commit("one: new")
    two.commit("two: new")
    await linked_poll(app, client)
    assert sorted(commits(north)) == ["one: new", "two: new"]
    await close(runtime, client)


@pytest.mark.anyio
async def test_a_submodule_is_a_work_tree_and_is_sensed(tmp_path: Path) -> None:
    lib = Repo(tmp_path / "lib")
    lib.commit("lib: base")
    parent = Repo(tmp_path / "parent")
    parent.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib.root), "sub")
    parent.commit("parent: add sub")
    sub = parent.root / "sub"
    assert (sub / ".git").is_file()
    data = tmp_path / "data"
    config.save_repos(data, [parent.root])
    north, client, runtime, app = build(tmp_path, repos=[parent.root])
    await linked_poll(app, client)
    await RepoList(data, app).add(str(sub))
    parent.commit("sub: new", cwd=sub)
    await linked_poll(app, client)
    new = [
        m["payload"] for m in north.messages.values() if m["payload"].get("subject") == "sub: new"
    ]
    assert [payload["repo"] for payload in new] == ["sub"]
    await close(runtime, client)


def test_edits_from_two_processes_never_lose_one(tmp_path: Path) -> None:
    roots = [Repo(tmp_path / f"r{n}").root for n in range(8)]
    data = tmp_path / "data"
    config.save_repos(data, [roots[0]])
    script = (
        "import sys; from pathlib import Path; from ppma_code import config; "
        "config.add_repo(Path(sys.argv[1]), Path(sys.argv[2]))"
    )
    workers = [
        subprocess.Popen([sys.executable, "-c", script, str(data), str(root)]) for root in roots[1:]
    ]
    assert [worker.wait(timeout=60) for worker in workers] == [0] * len(workers)
    assert sorted(config.load_repos(data)) == sorted(root.resolve() for root in roots)


@pytest.mark.anyio
async def test_a_repository_removed_and_added_back_starts_from_now(tmp_path: Path) -> None:
    one, two = Repo(tmp_path / "one"), Repo(tmp_path / "two")
    one.commit("one: old")
    two.commit("two: old")
    data = tmp_path / "data"
    config.save_repos(data, [one.root, two.root])
    north, client, runtime, app = build(tmp_path, repos=[one.root, two.root])
    app.first = False  # a pre-#663 connector after its first report: no roots on record
    app.sensor.roots = None
    await linked_poll(app, client)
    await close(runtime, client)

    # Stopped: `--remove-repo two`, which gets commits it is not watched for; started again.
    two.commit("two: while removed")
    north, client, runtime, app = build(tmp_path, repos=[one.root])
    await RepoList(data, app).add(str(two.root))
    two.commit("two: back")
    await linked_poll(app, client)
    assert commits(north) == ["two: back"]
    await close(runtime, client)
