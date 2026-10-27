"""Loopback-only saved engine connections API (Issue #1464).

These endpoints are NOT added to the versioned North Contract and never appear in
``contracts/generated``: they are the local setup UI's own surface, like the engine settings
router beside them. This module validates and maps errors only; every business operation is
the injected :class:`EngineProfiles` port, so the API never imports bootstrap, never reads
``engines.json`` and never sees a key.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response

from ppma.api.engine_settings import local_only
from ppma.hyper_agent.ports.engine_profiles import (
    EngineProfiles,
    ProfileActivation,
    ProfileConflict,
    ProfileCreate,
    ProfileDeletion,
    ProfileList,
    ProfileNotFound,
    ProfileRename,
    ProfileUnavailable,
    ProfileUpdate,
    ProfileView,
)
from ppma.hyper_agent.ports.settings import EngineView, Slot

MAX_IDEMPOTENCY_KEY = 200
"""Longest accepted ``Idempotency-Key``; longer is a fixed 422, never a truncated key."""

FAILURES = (ProfileNotFound, ProfileConflict, ProfileUnavailable, ValueError, OSError, RuntimeError)
"""What every route hands to :func:`_failed`; one tuple so no route can quietly miss a case.

``RuntimeError`` is the vault's own refusal (a locked or disallowed keychain answers it, not
``OSError``), and activation writes the slot's credential as well as reading it.
"""


def _idempotency_key(value: str | None) -> str | None:
    """The client's random key, or ``None``; a blank or over-long one is refused, not trimmed."""
    if value is None:
        return None
    key = value.strip()
    if not key:
        return None
    if len(key) > MAX_IDEMPOTENCY_KEY:
        raise HTTPException(status_code=422, detail="Invalid idempotency key")
    return key


def _conflict(exc: ProfileConflict) -> HTTPException:
    """409 naming the slots that still use a connection, so the owner knows what to switch."""
    if not exc.slots:
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=409, detail=f"{exc} (still in use by: {', '.join(exc.slots)})")


def _failed(exc: Exception) -> HTTPException:
    """Map a port failure to its fixed status: the reason is readable, never a secret."""
    if isinstance(exc, ProfileNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ProfileConflict):
        return _conflict(exc)
    if isinstance(exc, ProfileUnavailable):
        return HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, (OSError, RuntimeError)):
        return HTTPException(status_code=503, detail="The OS credential store is unavailable")
    raise exc


def router_for(profiles: EngineProfiles, *, setup_token: str) -> APIRouter:
    """Bind the saved-connections port without importing bootstrap or a vendor adapter."""

    def authorize(request: Request) -> None:
        local_only(request, setup_token)
        # Both verbs that carry a connection body must say so, like the settings PUT (#1464).
        if request.method in {"POST", "PUT", "PATCH"}:
            content_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
            if content_type != "application/json":
                raise HTTPException(status_code=415, detail="JSON body required")

    router = APIRouter(dependencies=[Depends(authorize)])

    @router.get("/_local/engine-profiles", response_model=ProfileList)
    def list_profiles(response: Response) -> ProfileList:
        """Saved connections and each slot's source marker; never reads a keychain entry."""
        response.headers["Cache-Control"] = "no-store"
        return profiles.profiles()

    @router.post("/_local/engine-profiles", response_model=ProfileView, status_code=201)
    def create_profile(
        payload: ProfileCreate,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> ProfileView:
        """Save a new named connection; it never becomes the running one by itself."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return profiles.create_profile(payload, _idempotency_key(idempotency_key))
        except FAILURES as exc:
            raise _failed(exc) from None

    @router.put("/_local/engine-profiles/{profile_id}", response_model=ProfileView)
    def update_profile(profile_id: str, payload: ProfileUpdate, response: Response) -> ProfileView:
        """Replace a saved connection's content as a new revision; never activates it."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return profiles.update_profile(profile_id, payload)
        except FAILURES as exc:
            raise _failed(exc) from None

    @router.patch("/_local/engine-profiles/{profile_id}", response_model=ProfileView)
    def rename_profile(profile_id: str, payload: ProfileRename, response: Response) -> ProfileView:
        """Rename a saved connection; no keychain access and no engine rebuild."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return profiles.rename_profile(profile_id, payload)
        except FAILURES as exc:
            raise _failed(exc) from None

    @router.post("/_local/engines/{slot}/activate-profile", response_model=EngineView)
    def activate_profile(
        slot: Slot,
        payload: ProfileActivation,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> EngineView:
        """Switch one slot to a saved connection's snapshot, built offline and hot-published."""
        response.headers["Cache-Control"] = "no-store"
        try:
            return profiles.activate_profile(slot, payload, _idempotency_key(idempotency_key))
        except FAILURES as exc:
            raise _failed(exc) from None

    @router.delete(
        "/_local/engine-profiles/{profile_id}",
        status_code=204,
        response_class=Response,
        responses={202: {"description": "Deleted; credential cleanup is pending a retry"}},
    )
    def delete_profile(profile_id: str, expected_revision: int, response: Response) -> Response:
        """Delete a saved connection; a credential the vault refused to drop is a 202."""
        headers = {"Cache-Control": "no-store"}
        try:
            outcome: ProfileDeletion = profiles.delete_profile(profile_id, expected_revision)
        except FAILURES as exc:
            raise _failed(exc) from None
        if outcome.status == "pending_cleanup":
            # The metadata is gone and only the vault entry is left: say so rather than
            # pretending the key is deleted (#1464 §8.3).
            return Response(status_code=202, headers=headers)
        return Response(status_code=204, headers=headers)

    return router
