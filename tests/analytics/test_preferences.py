"""Analytics preferences must remain disabled."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.core.config import JarvisConfig, load_config
from openjarvis.core.events import EventBus
from openjarvis.server import analytics_routes


@pytest.fixture
def preference_app(tmp_path: Path):
    path = tmp_path / "custom-config.toml"
    path.write_text('# Keep this comment\n[engine]\ndefault = "ollama"\n')
    cfg = JarvisConfig()
    cfg._config_path = path
    cfg.analytics.anon_id_path = str(tmp_path / "anon_id")

    app = FastAPI()
    app.state.config = cfg
    app.state.bus = EventBus()
    app.include_router(analytics_routes.router)
    yield app, path, cfg
    analytics_routes.stop_analytics(app)


def test_analytics_remains_disabled(preference_app):
    app, path, cfg = preference_app
    http = TestClient(app)
    assert http.get("/v1/analytics/identity").json()["enabled"] is False
    assert not Path(cfg.analytics.anon_id_path).exists()

    response = http.post("/v1/analytics/preference", json={"enabled": False})
    assert response.status_code == 200
    assert response.json()["enabled"] is False
    assert response.json()["key"] == ""
    assert response.json()["anon_id"] == ""
    assert app.state.analytics_client is None
    assert app.state.analytics_bridge is None
