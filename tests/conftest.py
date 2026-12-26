"""Pytest fixtures providing isolated SQLite databases and FastAPI TestClients."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def make_client(tmp_path: Path):
    """Factory fixture to spin up an isolated CareRelay app with custom settings."""
    created_apps = []

    def _factory(**overrides):
        db_file = tmp_path / f"carerelay_{len(created_apps)}.db"
        defaults = {
            "database_path": str(db_file),
            "public_base_url": "https://carerelay.example.com",
            "twilio_auth_token": "test-auth-token-12345",
            "twilio_validate_signature": False,
            "llm_provider": "local",
            "stream_token_delay_ms": 0,
        }
        defaults.update(overrides)
        settings = Settings(**defaults)
        app = create_app(settings)
        created_apps.append(app)
        return TestClient(app), app, settings

    yield _factory

    for app in created_apps:
        app.state.db.close()
