"""Loopback-only local HyperAgent setup API (Issue #289).

These endpoints are NOT added to the versioned North Contract. They are for the
local PPMA desktop setup UI, not app integrations or externally bound servers.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from ppma.hyper_agent.ports.engine_profiles import ProfileUnavailable
from ppma.hyper_agent.ports.local_install import CandidateList, InstallJob, InstallStart
from ppma.hyper_agent.ports.local_runtime import LocalRuntimeError
from ppma.hyper_agent.ports.settings import (
    DispatchAgentView,
    DispatchCheckIn,
    EngineSettings,
    EngineUpdate,
    EngineView,
    Kind,
    LocalAttach,
    LocalEngineView,
    LocalSelectionUpdate,
    Purpose,
    PurposeRouteUpdate,
    PurposeRouteView,
    RoutingCounts,
    RoutingUpdate,
    RoutingView,
    SettingsConflict,
    Slot,
    TrustUpdate,
)

_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def local_only(request: Request, setup_token: str) -> None:
    """Require a loopback peer, loopback Host and same-origin browser request.

    A desktop deployment must additionally bind the listener to loopback.
    This mitigates browser CSRF and DNS rebinding; it is not an OS-user auth
    boundary against an untrusted process already running under that user.
    """
    supplied = request.headers.get("X-PPMA-Setup-Token", "")
    # str compare_digest rejects non-ASCII characters with TypeError.
    # Reject malformed byte headers as unauthorized, never HTTP 500.
    valid = supplied.isascii() and hmac.compare_digest(
        supplied.encode("ascii"), setup_token.encode("ascii")
    )
    if not supplied or not valid:
        raise HTTPException(status_code=401, detail="Valid local setup token required")
    _local_peer(request)
    if request.method in {"PUT", "PATCH"}:
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
        if content_type != "application/json":
            raise HTTPException(status_code=415, detail="JSON body required")


def _local_peer(request: Request) -> None:
    """Reject non-loopback requests and browser origins on unauthenticated proof."""
    client = request.client.host if request.client else None
    host = request.headers.get("host", "")
    parsed = urlsplit("http://" + host)
    if (
        client not in {"127.0.0.1", "::1"}
        or parsed.hostname not in _LOOPBACK
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise HTTPException(status_code=403, detail="Settings API is local-only")
    origin = request.headers.get("origin")
    if origin is not None:
        expected = f"{request.url.scheme}://{host}"
        if origin.rstrip("/") != expected:
            raise HTTPException(status_code=403, detail="Cross-origin settings are forbidden")


def owner_proof_router(*, setup_token: str) -> APIRouter:
    """Allow the desktop to verify an attached PPMA without sending it the token.

    A random 256-bit challenge gets a keyed digest, never the raw owner token.
    Only the local host may request proof; no endpoint writes configuration.
    """
    router = APIRouter()

    @router.get("/_local/engines/owner-proof")
    def owner_proof(challenge: str, request: Request, response: Response) -> dict[str, str]:
        _local_peer(request)
        if not re.fullmatch(r"[0-9a-f]{64}", challenge):
            raise HTTPException(status_code=422, detail="Invalid owner challenge")
        response.headers["Cache-Control"] = "no-store"
        proof = hmac.new(
            setup_token.encode("utf-8"), bytes.fromhex(challenge), hashlib.sha256
        ).hexdigest()
        return {"proof": proof}

    return router


def router_for(manager: EngineSettings, *, setup_token: str) -> APIRouter:
    """Bind a Settings port without importing bootstrap or any vendor adapter."""

    def authorize(request: Request) -> None:
        local_only(request, setup_token)

    router = APIRouter(dependencies=[Depends(authorize)])

    @router.get("/_local/routing", response_model=RoutingView)
    def routing(response: Response) -> RoutingView:
        """The preference dial, the local engine and whether an API target is usable (#773 §9)."""
        response.headers["Cache-Control"] = "no-store"
        return manager.routing()

    @router.get("/_local/routing/diagnostics", response_model=RoutingCounts)
    def routing_diagnostics(response: Response) -> RoutingCounts:
        """How routing answered since this process started: counts and durations, never content."""
        response.headers["Cache-Control"] = "no-store"
        return manager.routing_counts()

    @router.put("/_local/routing", response_model=RoutingView)
    def update_routing(payload: RoutingUpdate, response: Response) -> RoutingView:
        """Save the dial, the interactive bound and the shadow switch; never a clearance."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.set_routing(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except OSError:
            raise HTTPException(status_code=503, detail="Unable to save engine settings") from None

    @router.put("/_local/routing/local", response_model=RoutingView)
    def attach_local(payload: LocalAttach, response: Response) -> RoutingView:
        """Bind a local service the owner already runs; nothing is downloaded here (#773 §8.2)."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.attach_local(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except OSError:
            raise HTTPException(status_code=503, detail="Unable to save engine settings") from None

    @router.delete("/_local/routing/local", response_model=RoutingView)
    async def detach_local(response: Response) -> RoutingView:
        """Forget the local engine and switch routing off; a managed model's files stay."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return await manager.detach_local()
        except OSError:
            raise HTTPException(status_code=503, detail="Unable to save engine settings") from None

    @router.delete("/_local/routing/local/model", response_model=LocalEngineView)
    async def delete_local_model(response: Response) -> LocalEngineView:
        """Delete the model PPMA installed, then leave the owner on the API alone (#773 §8.2).

        Refusals are answers, not best efforts: a model the owner already had, and one whose origin
        this PPMA never recorded, come back as 409 with the reason and nothing is deleted.
        """
        response.headers["Cache-Control"] = "no-store"
        try:
            return await manager.delete_local_model()
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except OSError:
            raise HTTPException(status_code=503, detail="Unable to save engine settings") from None

    @router.post("/_local/routing/local/start", response_model=LocalEngineView)
    async def start_local(response: Response) -> LocalEngineView:
        """Start again the runtime PPMA owns for the bound engine; never one the owner runs."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return await manager.restore_local()
        except OSError:
            raise HTTPException(status_code=503, detail="Unable to save engine settings") from None

    @router.post("/_local/routing/local/probe", response_model=LocalEngineView)
    async def probe_local(response: Response) -> LocalEngineView:
        """A non-generating check that the bound local engine answers and lists its model."""
        response.headers["Cache-Control"] = "no-store"
        return await manager.probe_local()

    @router.get("/_local/routing/local/candidates", response_model=CandidateList)
    def local_candidates(response: Response) -> CandidateList:
        """What this machine could install; the read half of the optional install flow.

        Read-only by design: it inspects the machine and filters the reviewed catalog, and never
        downloads, starts or probes a model. An install that never attaches a local engine gets an
        ``api_only`` answer here, which is a normal state, not an error.
        """
        response.headers["Cache-Control"] = "no-store"
        return manager.local_candidates()

    @router.put("/_local/routing/local/selection", response_model=RoutingView)
    def select_local_candidate(payload: LocalSelectionUpdate, response: Response) -> RoutingView:
        """Record the candidate the owner chose; nothing is installed or enabled (§773 §8.3)."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.select_local_candidate(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except OSError:
            raise HTTPException(status_code=503, detail="Unable to save engine settings") from None

    @router.get("/_local/routing/local/install", response_model=list[InstallJob])
    def list_installs(response: Response) -> list[InstallJob]:
        """Every install attempt this PPMA remembers, newest first (#773 §8.4).

        A record is the explanation of what happened, so a failed or cancelled attempt stays here
        instead of disappearing: the owner's next question is usually "what did it do".
        """
        response.headers["Cache-Control"] = "no-store"
        return list(manager.installs())

    @router.post("/_local/routing/local/install", response_model=InstallJob, status_code=202)
    async def start_install(payload: InstallStart, response: Response) -> InstallJob:
        """Open an install and start walking it; the answer is the job, not the result (§8.4).

        Accepted rather than created, because the download outlives the request. A candidate whose
        manifest digest this build has not pinned is refused here, so nothing is ever pulled from a
        tag that can be re-pointed.
        """
        response.headers["Cache-Control"] = "no-store"
        try:
            return await manager.start_install(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except OSError:
            raise HTTPException(status_code=503, detail="Unable to start the install") from None

    @router.get("/_local/routing/local/install/{job_id}", response_model=InstallJob)
    def get_install(job_id: str, response: Response) -> InstallJob:
        """One install job's record: its phase, its bytes, and why it ended if it did (§16)."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.install(job_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="No such install job") from None

    @router.post("/_local/routing/local/install/{job_id}/cancel", response_model=InstallJob)
    async def cancel_install(job_id: str, response: Response) -> InstallJob:
        """Stop an install; what already landed stays on disk for the next attempt (§8.4)."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.cancel_install(job_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="No such install job") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @router.post("/_local/routing/local/install/{job_id}/resume", response_model=InstallJob)
    async def resume_install(job_id: str, response: Response) -> InstallJob:
        """Continue a paused install; the step re-checks the disk instead of trusting a flag."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.resume_install(job_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="No such install job") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @router.post("/_local/routing/local/install/{job_id}/attach", response_model=RoutingView)
    def attach_install(job_id: str, response: Response) -> RoutingView:
        """Make a finished install the local engine and switch routing on, in one save (§8.5).

        The one action the install flow ends in. It refuses a job that has not finished, a model the
        runtime no longer holds at the pinned digest, and a second local endpoint, so the answer is
        either a complete new state or nothing written at all.
        """
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.attach_install(job_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="No such install job") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except LocalRuntimeError:
            raise HTTPException(
                status_code=503, detail="The local runtime did not answer"
            ) from None

    @router.get("/_local/engines", response_model=list[EngineView])
    def list_engines(response: Response) -> list[EngineView]:
        response.headers["Cache-Control"] = "no-store"
        return manager.views()

    @router.get("/_local/engines/models")
    async def available_models(kind: Kind, response: Response) -> dict[str, list[str] | str]:
        """Explicit, non-generating discovery; never infer from untrusted model names."""
        response.headers["Cache-Control"] = "no-store"
        return await manager.discover_models(kind)

    @router.get("/_local/engines/health", response_model=list[EngineView])
    async def engine_health(response: Response) -> list[EngineView]:
        """Opt-in bounded readiness probes; plain settings reads stay offline."""
        response.headers["Cache-Control"] = "no-store"
        return await manager.refresh_health()

    @router.get("/_local/engines/purposes", response_model=list[PurposeRouteView])
    def list_purposes(response: Response) -> list[PurposeRouteView]:
        """Advanced routes and process-local measurements; never engine credentials."""
        response.headers["Cache-Control"] = "no-store"
        return manager.purposes()

    @router.put("/_local/engines/purposes/{purpose}", response_model=PurposeRouteView)
    def update_purpose(
        purpose: Purpose, payload: PurposeRouteUpdate, response: Response
    ) -> PurposeRouteView:
        """An owner-only optional route, never an implicit paid connection test."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.set_purpose(purpose, payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except ProfileUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        except OSError:
            raise HTTPException(
                status_code=503, detail="Unable to save purpose model settings"
            ) from None

    @router.get("/_local/engines/dispatch", response_model=list[DispatchAgentView])
    def list_dispatch_agents(response: Response) -> list[DispatchAgentView]:
        """The dispatch roster (#855): detected CLIs and configured openai slots, no secrets."""
        response.headers["Cache-Control"] = "no-store"
        return manager.dispatch_agents()

    @router.put("/_local/engines/dispatch/{agent_id}", response_model=DispatchAgentView)
    def update_dispatch_agent(
        agent_id: str, payload: DispatchCheckIn, response: Response
    ) -> DispatchAgentView:
        """Check one dispatch agent in or out; the next dispatch reads it, no restart (#855)."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.set_dispatch(agent_id, payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except ProfileUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        except OSError:
            raise HTTPException(status_code=503, detail="Unable to save engine settings") from None

    @router.put("/_local/engines/{slot}", response_model=EngineView)
    def update_engine(slot: Slot, payload: EngineUpdate, response: Response) -> EngineView:
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.update(slot, payload)
        except SettingsConflict as exc:
            # A stale ``expected_revision`` is a conflict, not a malformed field: the caller must
            # re-read the slot instead of fixing its request (#1464 P07).
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except ProfileUnavailable as exc:
            # A settings file this build could not read is never written over (#1464 F46).
            raise HTTPException(status_code=503, detail=str(exc)) from None
        except (OSError, RuntimeError):
            raise HTTPException(
                status_code=503, detail="Unable to save engine settings or OS keychain credential"
            ) from None

    @router.put("/_local/engines/{slot}/trust", response_model=EngineView)
    def update_trust(slot: Slot, payload: TrustUpdate, response: Response) -> EngineView:
        """Pin what this slot's engine may see (ADR-0033 decision 6); never from its address."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return manager.set_trust(slot, payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except ProfileUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        except OSError:
            raise HTTPException(status_code=503, detail="Unable to save engine settings") from None

    @router.post("/_local/engines/{slot}/probe", response_model=EngineView)
    async def probe_unsaved_engine(
        slot: Slot, payload: EngineUpdate, response: Response
    ) -> EngineView:
        """Test draft credentials without changing the saved provider or its status."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return await manager.probe(slot, payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except (OSError, RuntimeError):
            raise HTTPException(status_code=503, detail="OS credential store unavailable") from None

    @router.post("/_local/engines/{slot}/test", response_model=EngineView)
    async def test_engine(slot: Slot, response: Response) -> EngineView:
        response.headers["Cache-Control"] = "no-store"
        return await manager.test(slot)

    return router
