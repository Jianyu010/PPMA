"""Optional loopback-only model settings website, separate from public PPMA APIs."""

from __future__ import annotations

import hmac
import secrets
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, ValidationError

from ppma.bootstrap.model_settings import ModelSettings, read_settings, write_settings

ASSETS = Path(__file__).parent / "settings_assets"
MAX_BODY = 16_384


class SettingsUpdate(BaseModel):
    """Updates never send stored API keys back to the browser."""

    settings: ModelSettings
    clear_keys: bool = False


def create_settings_app(token: str, *, path: Path | None = None) -> FastAPI:
    """Start a separate local admin UI guarded by an ephemeral bearer token."""
    if len(token) < 24:
        raise ValueError("Model settings access token is too short")
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def secure_browser(request: Request, call_next: Any) -> Any:
        """Reject DNS rebinding and cross-origin writes."""
        host_header = request.headers.get("host", "")
        host = urlsplit("http://" + host_header).hostname
        if host not in {"localhost", "127.0.0.1"}:
            return JSONResponse({"detail": "loopback host required"}, status_code=403)
        origin = request.headers.get("origin")
        if origin is not None:
            parsed = urlsplit(origin)
            if parsed.scheme != "http" or parsed.netloc != host_header:
                return JSONResponse({"detail": "cross-origin denied"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    def require_auth(authorization: str | None) -> None:
        candidate = (
            authorization[7:]
            if authorization and authorization.startswith("Bearer ")
            else ""
        )
        if not hmac.compare_digest(candidate, token):
            raise HTTPException(status_code=401, detail="Invalid settings token")

    @app.get("/")
    def page() -> HTMLResponse:
        return HTMLResponse((ASSETS / "index.html").read_text(encoding="utf-8"))

    @app.get("/settings.css")
    def css() -> FileResponse:
        return FileResponse(ASSETS / "settings.css", media_type="text/css")

    @app.get("/settings.js")
    def js() -> FileResponse:
        return FileResponse(ASSETS / "settings.js", media_type="text/javascript")

    @app.get("/api/settings")
    def get_config(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_auth(authorization)
        return read_settings(path).public()

    @app.put("/api/settings")
    async def put_config(
        request: Request, authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        require_auth(authorization)
        body = await request.body()
        if len(body) > MAX_BODY:
            raise HTTPException(status_code=413, detail="Settings request too large")
        try:
            payload = SettingsUpdate.model_validate_json(body)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="Invalid settings") from exc
        return write_settings(
            payload.settings, path=path, clear_keys=payload.clear_keys
        ).public()

    @app.get("/api/cli")
    def cli_availability(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_auth(authorization)
        return {
            name: {
                "installed": shutil.which(name) is not None,
                "authenticated": None,
                "runtime_supported": False,
            }
            for name in ("claude", "codex", "gemini")
        }

    return app


def fresh_token() -> str:
    """Generate a one-process token to type into the browser once."""
    return secrets.token_urlsafe(32)
