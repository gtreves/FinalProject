"""FastAPI application factory."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from src.api.routers import agent_router, auth_router, health_router, ws_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)

WEB_DIR = Path(__file__).resolve().parents[1] / "web"


def create_app() -> FastAPI:
    app = FastAPI(
        title="Store Support Agent API",
        description=(
            "Customer support API with email-only auth (intentional demo "
            "simplification — no passwords), Claude tool-use, and MCP-backed "
            "store data tools. Login is per-IP rate-limited."
        ),
        version="1.0.0",
    )
    app.include_router(health_router.router)
    app.include_router(auth_router.router)
    app.include_router(agent_router.router)
    app.include_router(ws_router.router)

    # The chat client is served from the API itself, so browser calls to
    # /auth/login and /ask stay same-origin and need no CORS configuration.
    app.mount("/ui", StaticFiles(directory=WEB_DIR, html=True), name="ui")

    @app.get("/", include_in_schema=False)
    def index() -> RedirectResponse:
        return RedirectResponse(url="/ui/")

    return app


app = create_app()
