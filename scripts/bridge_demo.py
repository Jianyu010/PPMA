"""Configure once, then start/stop the local native-App demo with one command (PPMA#378)."""

import argparse
import getpass
import json
import os
import secrets
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any

import httpx

from scripts.bridge_demo_process import alive, check_ports, launcher_lock, save, spawn, stop

ROOT = Path(__file__).resolve().parents[1]
APPS = {"calendar": 8001, "diet": 8002, "workout": 8003, "health": 8004, "mail": 8005}


def python_at(root: Path) -> str:
    """Use each checkout's own installed environment."""
    path = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not path.is_file():
        raise RuntimeError(f"Run uv sync --locked in {root} first.")
    return str(path)


def setup(path: Path) -> None:
    """Persist model configuration once, with the API key entered without echo."""
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(old, dict):
        raise RuntimeError(
            "Stored demo settings must be a JSON object; delete the file and re-run setup."
        )
    endpoint = old.get("base_url") or os.environ.get("PPMA_LLM_BASE_URL", "")
    model = old.get("model") or os.environ.get("PPMA_LLM_MODEL", "")
    endpoint = input(f"Model base URL [{endpoint}]: ").strip() or endpoint
    model = input(f"Model name [{model}]: ").strip() or model
    if not endpoint or not model:
        raise RuntimeError("A model URL and name are required.")
    key = getpass.getpass("API key (blank keeps saved/environment key): ")
    key = key or old.get("api_key") or os.environ.get("PPMA_LLM_API_KEY", "")
    config = {
        **old,
        "agent": "openai",
        "base_url": endpoint,
        "model": model,
        "api_key": key,
        "suite": old.get("suite") or str(ROOT.parent / "ppma-health-suite"),
        "port": old.get("port", 8765),
    }
    save(path, config)
    print(f"Saved local configuration in {path}. Do not share this file.")


def ready(
    client: httpx.Client,
    url: str,
    records: list[dict[str, Any]],
    cancel: Path | None = None,
) -> None:
    """Require a real successful API read and fail early on process exit or cancellation."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if cancel is not None and cancel.exists():
            raise RuntimeError("Demo startup cancelled by stop request.")
        if any(not alive(record) for record in records):
            raise RuntimeError("A service exited during startup; see the demo logs.")
        try:
            if client.get(url).is_success:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"Startup timed out at {url}; see the demo logs.")


def start(path: Path, *, open_pages: bool) -> None:
    """Start real native apps in pairing mode; no model questions are sent by startup."""
    if not path.exists():
        raise RuntimeError("Run python -m scripts.bridge_demo setup once first.")
    root = path.parent
    # Serialize starts only. stop() can signal cancellation and then wait for this
    # startup lock, so a stuck readiness probe remains cancellable.
    with launcher_lock(root / "startup.lock"):
        base, feed_port, app_ports, owner = _start_serialized(path, root)

    print("Demo is ready. Link apps in PPMA; existing links resume automatically.")
    print(f"PPMA: {base}/app/ | Feed: http://127.0.0.1:{feed_port}/")
    print(f"Logs: {root / 'logs'}")
    if open_pages:
        try:
            webbrowser.open(base + "/app/#token=" + owner)
            for app_port in (app_ports["diet"], app_ports["calendar"], feed_port):
                webbrowser.open(f"http://127.0.0.1:{app_port}/")
        except (OSError, webbrowser.Error) as exc:
            print(f"Demo browser warning: {exc}", file=sys.stderr)


def _start_serialized(
    path: Path, root: Path
) -> tuple[str, int, dict[str, int], str]:
    """Start one stack while a separate startup-only lock prevents overlapping starts."""
    config = json.loads(path.read_text(encoding="utf-8"))
    state = root / "processes.json"
    state_lock = root / "launcher.lock"
    cancel = root / "stop-requested.json"
    with launcher_lock(state_lock, blocking=True):
        cancel.unlink(missing_ok=True)
        previous = json.loads(state.read_text(encoding="utf-8")) if state.exists() else []
        if any(alive(record) for record in previous):
            raise RuntimeError("This demo is already running. Use status or stop first.")
    if not isinstance(config, dict):
        raise RuntimeError("Demo settings must be a JSON object.")
    suite_value = config.get("suite")
    if not isinstance(suite_value, str) or not suite_value.strip():
        raise RuntimeError("Missing or invalid suite path; run setup first.")
    suite = Path(suite_value).resolve()
    ppma_python, suite_python = python_at(ROOT), python_at(suite)

    def valid_port(value: Any, name: str) -> int:
        try:
            if isinstance(value, bool):
                raise ValueError
            port_number = int(value)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"Invalid {name} port in demo settings.") from exc
        if not 1 <= port_number <= 65535:
            raise RuntimeError(f"Invalid {name} port in demo settings.")
        return port_number

    port = valid_port(config.get("port", 8765), "PPMA")
    configured_apps = config.get("app_ports", {})
    if not isinstance(configured_apps, dict):
        raise RuntimeError("app_ports must be a JSON object.")
    app_ports = {
        name: valid_port(configured_apps.get(name, default), name) for name, default in APPS.items()
    }
    feed_port = valid_port(config.get("feed_port", 8099), "feed")
    # Validate duplicates and obvious conflicts before doing any work. Each service is
    # probed again immediately before spawn to close the long PPMA-readiness race window.
    check_ports([port, *app_ports.values(), feed_port])
    for name in (*APPS, "megaentrance"):
        if not (suite / "apps" / name / "ui" / "dist" / "index.html").is_file():
            raise RuntimeError(f"Build the suite UI first: cd {suite}; pnpm build")
    guide = suite / "guide" / "bridge-user-demo.md"
    if not guide.is_file():
        raise RuntimeError(
            "Update the suite to include native pairing and guide/bridge-user-demo.md."
        )
    (root / "logs").mkdir(parents=True, exist_ok=True)
    owner_file = root / "owner-token.json"
    owner = (
        json.loads(owner_file.read_text(encoding="utf-8"))
        if owner_file.exists()
        else secrets.token_urlsafe(32)
    )
    save(owner_file, owner)
    base = f"http://127.0.0.1:{port}"
    env = {**os.environ, "PPMA_NATIVE_DIR": str(root / "native"), "PYTHONUTF8": "1"}
    ppma_env = {
        **env,
        "PPMA_OWNER_TOKEN": owner,
        "PPMA_LLM_BASE_URL": config.get("base_url", ""),
        "PPMA_LLM_MODEL": config.get("model", ""),
        "PPMA_LLM_API_KEY": config.get("api_key", ""),
    }
    app_env = {
        key: value
        for key, value in env.items()
        if key not in {"PPMA_OWNER_TOKEN", "PPMA_LLM_API_KEY", "PPMA_TOKEN"}
    }
    app_env.update(
        PPMA_LINK_MODE="bridge", PPMA_SPACE="me", PPMA_URL=base, PPMA_SUITE_DATA=str(root / "apps")
    )
    records: list[dict[str, Any]] = []

    def ensure_not_cancelled() -> None:
        if cancel.exists():
            raise RuntimeError("Demo startup cancelled by stop request.")

    def launch(
        name: str,
        args: list[str],
        cwd: Path,
        environment: dict[str, str],
        service_port: int,
    ) -> None:
        # The short state lock coordinates with stop(): after stop writes the cancel
        # marker, no later launch can pass this check and append a new untracked process.
        with launcher_lock(state_lock, blocking=True):
            ensure_not_cancelled()
            check_ports([service_port])
            record = spawn(name, args, cwd, environment, root)
            records.append(record)
            save(state, records)

    try:
        launch(
            "ppma",
            [
                ppma_python,
                "-m",
                "ppma.cli",
                "serve",
                "--auth",
                "strict",
                "--agent",
                config.get("agent", "openai"),
                "--port",
                str(port),
                "--data-dir",
                str(root / "ppma"),
                "--suite-guide",
                str(guide),
                "--calibration",
                str(suite / "guide" / "calibration.toml"),
            ],
            ROOT,
            ppma_env,
            port,
        )
        with httpx.Client(
            trust_env=False, timeout=4, headers={"Authorization": f"Bearer {owner}"}
        ) as client:
            # Probe PPMA itself, not the Bridge app listing, which may contact stale linked apps.
            ready(client, base + "/app/", records, cancel)
            for name, app_port in app_ports.items():
                launch(
                    name,
                    [suite_python, "-m", f"{name}_app.main"],
                    suite,
                    {**app_env, f"{name.upper()}_PORT": str(app_port)},
                    app_port,
                )
            ensure_not_cancelled()
            receipt = client.put(
                base + "/v0/apps/megaentrance/manifest",
                json={"app": "megaentrance", "version": "0.1.0", "display_name": "Mega-entrance"},
            )
            receipt.raise_for_status()
            ensure_not_cancelled()
            credential = client.post(
                base + "/v0/apps/megaentrance/token", json={"revoke_previous": True}
            )
            credential.raise_for_status()
            token_data = credential.json()
            if (
                not isinstance(token_data, dict)
                or not isinstance(token_data.get("token"), str)
                or not token_data["token"]
            ):
                raise RuntimeError("Demo API returned no valid app token.")
            launch(
                "megaentrance",
                [suite_python, "-m", "megaentrance_app.app"],
                suite,
                {
                    **app_env,
                    "PPMA_TOKEN": token_data["token"],
                    "MEGAENTRANCE_PORT": str(feed_port),
                },
                feed_port,
            )
            # Readiness probes must not forward the owner's bearer to an App.
            with httpx.Client(trust_env=False, timeout=4) as app_client:
                ready(app_client, f"http://127.0.0.1:{feed_port}/api/feed", records, cancel)
                for app_port in app_ports.values():
                    ready(app_client, f"http://127.0.0.1:{app_port}/docs", records, cancel)
            ensure_not_cancelled()
    except BaseException:
        try:
            stop(records)
        except Exception as exc:
            print(f"Demo cleanup warning: {exc}", file=sys.stderr)
        finally:
            with launcher_lock(state_lock, blocking=True):
                save(state, [record for record in records if alive(record)])
        raise

    return base, feed_port, app_ports, owner


def _stop_owned_snapshot(root: Path) -> None:
    """Stop the currently tracked records while no new start can begin."""
    state = root / "processes.json"
    state_lock = root / "launcher.lock"
    with launcher_lock(state_lock, blocking=True):
        records = json.loads(state.read_text(encoding="utf-8")) if state.exists() else []
    try:
        stop(records)
    finally:
        with launcher_lock(state_lock, blocking=True):
            current = json.loads(state.read_text(encoding="utf-8")) if state.exists() else []
            save(state, [record for record in current if alive(record)])


def stop_demo(path: Path) -> None:
    """Cancel an active startup if needed, then stop the owned stack under startup exclusion."""
    root = path.parent
    startup_lock = root / "startup.lock"
    cancel = root / "stop-requested.json"

    # Fast path: when no start is running, take the startup lock immediately so a new
    # start cannot race this stop. No cancellation marker is needed in that case.
    try:
        with launcher_lock(startup_lock):
            cancel.unlink(missing_ok=True)
            _stop_owned_snapshot(root)
            return
    except RuntimeError as exc:
        if str(exc) != "Another demo launcher command is already running.":
            raise

    # A start owns startup.lock. Ask it to abort; its readiness/launch checkpoints see
    # this marker, clean up their partial records, and release startup.lock. Then wait
    # for that release, take ownership of the lock, and reconcile any leftovers.
    save(cancel, {"requested": True})
    with launcher_lock(startup_lock, blocking=True):
        try:
            _stop_owned_snapshot(root)
        finally:
            cancel.unlink(missing_ok=True)


def main() -> int:
    """One local entrypoint for saved configuration and process lifecycle."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "start", "stop", "status"))
    parser.add_argument(
        "--config", type=Path, default=ROOT / ".ppma/user-experience-demo/settings.json"
    )
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()
    try:
        path = args.config.resolve()
        if args.action == "setup":
            setup(path)
        elif args.action == "start":
            start(path, open_pages=not args.no_open)
        else:
            state = path.parent / "processes.json"
            if args.action == "stop":
                stop_demo(path)
                print("Stopped services owned by this launcher. Data/configuration kept.")
            else:
                records = json.loads(state.read_text(encoding="utf-8")) if state.exists() else []
                if not records:
                    print("No services managed by this launcher (manual starts are not tracked).")
                for record in records:
                    print(f"{record['name']}: {'running' if alive(record) else 'stopped'}")
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, httpx.HTTPError) as exc:
        # Do not print model URLs/keys or response bodies from configuration.
        print(
            f"Demo error: {exc}"
            if not isinstance(exc, httpx.HTTPError)
            else "Demo API startup failed; check the logs.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
