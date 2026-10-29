"""CPU/RSS gauges are measurements, isolated to one runtime and never model calls (#773)."""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime

import pytest

from ppma.hyper_agent.adapters.local.resources import LocalResources, Process, process_tree
from ppma.hyper_agent.ports.settings import LocalEngineView


def _view(model: str = "qwen3:8b") -> LocalEngineView:
    return LocalEngineView(
        deployment_mode="external",
        model=model,
        base_url="http://127.0.0.1:11434/v1",
    )


def _process(pid: int = 10, cpu: float = 2, started: str = "first") -> Process:
    return Process(pid, 1, started, cpu, 1024**3, "ollama")


def test_only_the_configured_listener_and_its_descendants_count() -> None:
    calls: list[list[str]] = []

    def run(argv: list[str]) -> str:
        calls.append(argv)
        if argv[0] == "lsof":
            return "p10\nf3\n"
        return (
            "10 1 Mon Oct 26 11:00:00 2026 01:02.30 100 /opt/bin/ollama\n"
            "11 10 Mon Oct 26 11:01:00 2026 00:05.00 200 /opt/bin/ollama\n"
            "12 11 Mon Oct 26 11:02:00 2026 1-02:03:04 300 /opt/bin/helper\n"
            "20 1 Mon Oct 26 11:00:00 2026 10:00.00 99999 /opt/bin/ollama\n"
        )

    result = process_tree("http://127.0.0.1:11435/v1", run=run)
    assert [row.pid for row in result] == [10, 11, 12]
    assert [row.cpu_seconds for row in result] == [62.3, 5, 93784]
    assert sum(row.rss_bytes for row in result) == 600 * 1024
    assert "-iTCP@127.0.0.1:11435" in calls[0]
    assert "comm=" in calls[1][-1]
    assert "args" not in calls[1][-1]


@pytest.mark.parametrize("endpoint", ["https://127.0.0.1:11434", "http://example.org:11434"])
def test_remote_endpoints_are_never_observed(endpoint: str) -> None:
    def forbidden(argv: list[str]) -> str:
        pytest.fail("no OS command should run")

    with pytest.raises(ValueError, match="loopback HTTP"):
        process_tree(endpoint, run=forbidden)


@pytest.mark.parametrize("listener", ["", "p10\np20", "p99", "p10"])
def test_unknown_listener_is_not_zero_usage(listener: str) -> None:
    def run(argv: list[str]) -> str:
        return listener if argv[0] == "lsof" else "10 1 Mon Oct 26 11:00:00 2026 00:00 20 python"

    with pytest.raises(OSError, match="listener"):
        process_tree("http://127.0.0.1:11434", run=run)


@pytest.mark.anyio
async def test_cpu_uses_interval_deltas_memory_uses_rss_and_stale_is_unknown() -> None:
    now = [100.0]
    rows: list[tuple[Process, ...]] = [(_process(),)]
    monitor = LocalResources(
        _view,
        read=lambda _: rows[0],
        system="Darwin",
        monotonic=lambda: now[0],
        clock=lambda: datetime(2026, 10, 26, tzinfo=UTC),
    )
    pending = monitor.snapshot()
    assert pending is not None
    assert pending["status"] == "sampling"
    await monitor.sample()
    first = monitor.snapshot()
    assert first is not None
    assert first["cpu_percent"] is None
    assert first["memory_bytes"] == 1024**3
    rows[0] = (_process(cpu=7),)
    now[0] += 2
    await monitor.sample()
    current = monitor.snapshot()
    assert current is not None
    assert current["cpu_percent"] == 250, "100% is one core, not a cap"
    assert current["sampled_at"] == "2026-10-26T00:00:00+00:00"
    now[0] += 7
    stale = monitor.snapshot()
    assert stale is not None
    assert stale["status"] == "stale"
    assert stale["memory_bytes"] is None
    assert stale["cpu_percent"] is None


@pytest.mark.anyio
async def test_new_runner_pid_reuse_counter_reset_and_read_failure_need_a_new_baseline() -> None:
    now = [100.0]
    rows: list[tuple[Process, ...]] = [(_process(),)]
    failed = [False]

    def read(_: str) -> tuple[Process, ...]:
        if failed[0]:
            raise OSError("permission denied")
        return rows[0]

    monitor = LocalResources(_view, read=read, system="Linux", monotonic=lambda: now[0])
    await monitor.sample()
    for change in (
        (_process(cpu=5), _process(pid=11)),  # a new runner
        (_process(cpu=6, started="second"),),  # reused pid + exited runner
        (_process(cpu=0, started="second"),),  # reset CPU clock
    ):
        rows[0] = change
        now[0] += 2
        await monitor.sample()
        result = monitor.snapshot()
        assert result is not None
        assert result["cpu_percent"] is None
    failed[0] = True
    now[0] += 2
    await monitor.sample()
    result = monitor.snapshot()
    assert result is not None
    assert result["status"] == "unavailable"
    assert result["memory_bytes"] is None
    failed[0] = False
    await monitor.sample()
    result = monitor.snapshot()
    assert result is not None
    assert result["cpu_percent"] is None


@pytest.mark.anyio
async def test_switch_detach_and_unsupported_hosts_do_not_relabel_an_old_sample() -> None:
    view = [_view()]
    reads = []

    def read(endpoint: str) -> tuple[Process, ...]:
        reads.append(endpoint)
        return (_process(),)

    monitor = LocalResources(lambda: view[0], read=read, system="Darwin")
    await monitor.sample()
    view[0] = _view("llama3.2:3b")
    result = monitor.snapshot()
    assert result is not None
    assert result["model"] == "llama3.2:3b"
    assert result["memory_bytes"] is None
    await monitor.sample()
    result = monitor.snapshot()
    assert result is not None
    assert result["cpu_percent"] is None
    view[0] = LocalEngineView()
    await monitor.sample()
    assert monitor.snapshot() is None
    assert len(reads) == 2, "no configured runtime means no OS work"
    unsupported = LocalResources(_view, read=read, system="Windows")
    await unsupported.sample()
    result = unsupported.snapshot()
    assert result is not None
    assert result["status"] == "unsupported"
    assert len(reads) == 2


@pytest.mark.anyio
async def test_os_work_does_not_block_the_loop_and_shutdown_drains_the_sampler() -> None:
    entered, release = threading.Event(), threading.Event()
    view = [_view()]

    def read(_: str) -> tuple[Process, ...]:
        entered.set()
        assert release.wait(2)
        return (_process(),)

    monitor = LocalResources(lambda: view[0], read=read, system="Darwin")
    monitor.start()
    monitor.start()  # the lifespan cannot accidentally create a second sampler
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        view[0] = _view("other:3b")  # old OS read is in flight
        await asyncio.sleep(0)
        result = monitor.snapshot()
        assert result is not None
        assert result["memory_bytes"] is None
    finally:
        release.set()
        await monitor.close()
    result = monitor.snapshot()
    assert result is not None
    assert result["status"] == "sampling"
