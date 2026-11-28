"""FastAPI application entrypoint, lifespan management, and frontend static serving."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import router
from app.config import Settings, get_settings
from app.database.session import init_db_manager
from app.services import LedgerMindCoordinator

FRONTEND_DIR = Path(__file__).parent / "frontend"


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    settings = custom_settings or get_settings()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        db_manager = init_db_manager(settings.database_url)
        coordinator = LedgerMindCoordinator(settings=settings, db_manager=db_manager)
        app_instance.state.coordinator = coordinator
        await coordinator.startup()
        try:
            yield
        finally:
            await coordinator.shutdown()
            await db_manager.dispose()

    app_instance = FastAPI(
        title="LedgerMind AI",
        description="Autonomous Financial Watchdog built on Google Antigravity primitives.",
        version="0.1.0",
        lifespan=lifespan,
    )
    app_instance.include_router(router)

    if FRONTEND_DIR.exists():
        app_instance.mount(
            "/static",
            StaticFiles(directory=str(FRONTEND_DIR)),
            name="frontend-static",
        )

        @app_instance.get("/", include_in_schema=False)
        async def serve_dashboard() -> FileResponse:
            return FileResponse(FRONTEND_DIR / "index.html")

    return app_instance


app = create_app()
