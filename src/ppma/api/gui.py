"""Serves PPMA's own GUI (feed, model setup, linked apps) as static files at ``/app/``.

The GUI is a client of PPMA like any other: plain HTML/CSS/ES modules in ``gui_assets/`` that talk
to PPMA over HTTP only, never by importing ``ppma``. It is served from PPMA's own origin so the
loopback-only ``/_local/*`` settings routes can require a same-origin browser request. Any desktop
shell (``desktop/``, ADR-0027) or a plain browser opens ``http://127.0.0.1:<port>/app/``.
Specification: ``docs/specs/ppma-app.md``.
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

ASSETS = Path(__file__).with_name("gui_assets")
MOUNT = "/app"


def mount_gui(app: FastAPI) -> None:
    """Serve the GUI at ``/app/`` and send a bare ``/`` there."""

    async def home() -> RedirectResponse:
        return RedirectResponse(f"{MOUNT}/")

    app.add_api_route("/", home, methods=["GET"], include_in_schema=False)
    app.mount(MOUNT, StaticFiles(directory=ASSETS, html=True), name="gui")
