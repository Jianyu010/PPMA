"""#773 §20 D06: a download that dies leaves the API path answering.

D06 asks for two things when the disk is short or the space moves under a download: refuse before
bytes are pulled when the numbers do not fit, and fail *safely* when the transfer itself stops —
"API 仍可用". The first half and the dead-transfer record already have tests
(``test_a_disk_that_no_longer_holds_the_download_says_by_how_much``,
``test_a_download_that_stopped_is_a_recorded_failure_the_owner_can_resume``); what no test said is
the last clause. This one follows a failed download into the composed chain: the failure stays on
the job record, the local engine stays uninstalled, and the owner's next question is answered by
the API — one call, no switch, no failure, and no second attempt at the download.

That last point is the one worth stating: an install that died must not be retried by a *foreground
question*, and its failure must not be smeared onto the routing counters as if the API had been an
outage.

Offline: the runtime is a stand-in whose ``pull`` raises, so the failure is the transfer's and not a
socket's.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from ppma.bootstrap import build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.adapters.agents.shadow_pairs import ShadowPairs
from ppma.hyper_agent.ports.local_install import (
    InstallError,
    InstallJob,
    InstallPhase,
    InstallStart,
)
from ppma.hyper_agent.ports.local_runtime import LocalRuntimeError
from ppma.hyper_agent.ports.settings import EngineUpdate, RoutingUpdate, ShadowUpdate
from tests.bootstrap.test_local_flow_end_to_end import API_URL, _interactive_ask, _Leg, _router_of
from tests.hyper_agent.test_engine_routing_settings import (
    TERMINAL,
    _FakeRuntime,
    _fixed_machine,
    _manager,
)
from tests.hyper_agent.test_engine_runtime import MemorySecrets

FOUR_B_DIGEST = "sha256:359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7"
"""The reviewed qwen3-4b entry's digest, so the stand-in answers for the candidate it was asked."""

CLICK = InstallStart(catalog_id="qwen3-4b", snapshot_id="snap-fixed", idempotency_key="click-1")


def test_a_download_that_dies_leaves_the_api_answering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D06: the failure is recorded on the job, and the API path is untouched by it."""
    _fixed_machine(monkeypatch)
    settings = tmp_path / "engines.json"
    runtime = _FakeRuntime(digest=FOUR_B_DIGEST)
    manager = _manager(settings, monkeypatch, install_runtime=runtime)
    manager.update("main", EngineUpdate(kind="openai", base_url=API_URL, model="api-model"))
    # Routing is on, and at the API-first end, *before* the install fails: the failure is not what
    # switches the feature on or off, and the owner's preference has to outlive it.
    manager.set_routing(
        RoutingUpdate(enabled=True, strictness=100, shadow=ShadowUpdate(enabled=True))
    )

    def broken_pull(model: str, *, on_progress: object = None) -> None:
        """Take the attempt, then stop the way a dead transfer stops."""
        runtime.pulls.append(model)
        raise LocalRuntimeError("the transfer stopped", transient=True)

    monkeypatch.setattr(runtime, "pull", broken_pull)

    job = asyncio.run(_walked(manager, CLICK))

    # The transfer is the only thing that failed, and the record says which phase it died in
    # rather than blaming the machine: no benchmark ran, because nothing had landed to measure.
    assert job.phase is InstallPhase.FAILED
    assert job.error is InstallError.DOWNLOAD_FAILED
    assert "the transfer stopped" in (job.error_detail or "")
    assert job.probe_seconds is None
    assert runtime.pulls == ["qwen3:4b"], "one attempt, not a retry loop"
    assert runtime.probes == [], "a download that never landed is not benchmarked"
    assert manager.installs() == (job,), "the attempt is remembered once"

    # What the owner is left with: nothing installed, nothing bound, and the API slot still what
    # makes routing usable. A failed local install is not a routing failure.
    view = manager.routing()
    assert (view.local.deployment_mode, view.local.status) == ("none", "not_installed")
    assert view.local.base_url is None
    assert view.api_ready is True
    assert (view.settings.enabled, view.settings.strictness) == (True, 100)
    # A record of a failed attempt is not an installation: nothing is reported as installed,
    # removable or reclaimable, so a half-walked job cannot be mistaken for a model on disk.
    assert view.local.installed_model is None
    assert (view.local.removable, view.local.reclaimable_bytes) == (False, None)
    assert (tmp_path / "local-installs.json").exists(), "the record is kept so it can be resumed"

    # The composed chain inherits that state and answers the next question from the API.
    record = (tmp_path / "local-installs.json").read_bytes()
    api = _Leg("api", "the api said this", request_id="ask-1")
    monkeypatch.setattr(
        EngineManager, "_build", lambda self, value, secret: api if value["kind"] else None
    )
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_secrets=MemorySecrets(),
        engine_settings_path=settings,
        inference="live",
    )
    router = _router_of(app.state.core._events._asks._agent)
    store = router._shadow
    assert isinstance(store, ShadowPairs)

    answer = asyncio.run(app.state.core._events._asks._agent.ask(_interactive_ask()))

    assert (answer.text, answer.provenance.adapter) == ("the api said this", "api")
    assert answer.calls == 1
    assert len(api.seen) == 1
    # A dead install is not resumed, retried or cancelled behind the owner's back. Read from the
    # bytes rather than from a counter: this file is rewritten on every state change, so an equal
    # file is the statement that nothing touched the job while a question was answered.
    assert (tmp_path / "local-installs.json").read_bytes() == record
    assert store.counts().skips == {}, "API-only never resolves a local/shadow target"

    # The failure belongs to the job record, not to the routing counters: this ask was a plain
    # API-only reply (no routed choice to report), and nothing about it counts as failed.
    counts = manager.routing_counts()
    assert (counts.asks, counts.switched, counts.failed) == (0, 0, 0)


async def _walked(manager: EngineManager, change: InstallStart) -> InstallJob:
    """Open one install and wait for its walk to stop; the walk itself runs on this loop."""
    job = await manager.start_install(change)
    for _ in range(400):
        record = manager.install(job.job_id)
        if record.phase in TERMINAL:
            return record
        await asyncio.sleep(0.01)
    raise AssertionError(f"install {job.job_id} never stopped walking")
