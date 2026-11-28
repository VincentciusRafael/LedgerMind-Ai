"""Shared pytest fixtures for isolated SQLite databases and test settings."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.main import create_app
from app.services import LedgerMindCoordinator


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    db_file = tmp_path / "test_ledgermind.db"
    traces_dir = tmp_path / "traces"
    return Settings(
        app_env="testing",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        llm_provider="mock",
        traces_dir=traces_dir,
        enable_file_traces=True,
        demo_seed_on_startup=True,
        bypass_quiet_hours_in_demo=True,
    )


@pytest.fixture()
async def app_with_coordinator(test_settings: Settings):
    app = create_app(test_settings)
    async with app.router.lifespan_context(app):
        coord: LedgerMindCoordinator = app.state.coordinator
        yield app, coord
