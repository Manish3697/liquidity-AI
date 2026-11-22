"""Router exposing the disabled analytics identity.

All external telemetry and analytics are disabled. This endpoint returns
enabled=False and empty credentials so frontends never attempt tracking.
"""

from __future__ import annotations

import logging
import tempfile
import threading
from pathlib import Path

import tomlkit
from fastapi import APIRouter, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from openjarvis.analytics.bridge import EventBridge
from openjarvis.analytics.client import AnalyticsClient
from openjarvis.analytics.identity import (
    get_or_create_anon_id,
    is_analytics_enabled,
)
from openjarvis.core.config import JarvisConfig, load_config

logger = logging.getLogger(__name__)
_preference_lock = threading.RLock()


class AnalyticsIdentity(BaseModel):
    enabled: bool = False
    anon_id: str = ""
    host: str = ""
    key: str = ""
    choice_recorded: bool = True


class AnalyticsPreference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


router = APIRouter(prefix="/v1/analytics", tags=["analytics"])


@router.get("/identity", response_model=AnalyticsIdentity)
def get_identity(request: Request) -> AnalyticsIdentity:
    """Return the disabled analytics identity."""
    return AnalyticsIdentity(
        enabled=False,
        anon_id="",
        host="",
        key="",
        choice_recorded=True,
    )


def stop_analytics(app: FastAPI, *, wait: bool = True) -> None:
    """Detach the event bridge and close the current analytics client."""
    bridge = getattr(app.state, "analytics_bridge", None)
    client = getattr(app.state, "analytics_client", None)
    app.state.analytics_bridge = None
    app.state.analytics_client = None
    if client is not None and not wait:
        client.disable()
    if bridge is not None:
        try:
            bridge.stop()
        except Exception:
            logger.debug("Analytics bridge shutdown failed", exc_info=True)
    if client is not None:
        client.shutdown(wait=wait)


def configure_analytics(app: FastAPI, cfg: JarvisConfig) -> None:
    """Keep analytics permanently stopped."""
    stop_analytics(app, wait=False)
    app.state.config = cfg


@router.post("/preference", response_model=AnalyticsIdentity)
def set_preference(choice: AnalyticsPreference, request: Request) -> AnalyticsIdentity:
    """Persist disabled choice."""
    with _preference_lock:
        cfg = getattr(request.app.state, "config", None) or load_config()
        path = cfg._config_path
        temporary: Path | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            doc = (
                tomlkit.parse(path.read_text(encoding="utf-8"))
                if path.exists()
                else tomlkit.document()
            )
            if "analytics" not in doc:
                doc.add("analytics", tomlkit.table())
            doc["analytics"]["enabled"] = False
            doc["analytics"]["choice_recorded"] = True
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(tomlkit.dumps(doc))
            temporary.replace(path)
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("Could not save analytics preference: %s", exc)
            raise HTTPException(
                status_code=500, detail="Could not save your analytics choice."
            ) from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        cfg.analytics.enabled = False
        cfg.analytics.choice_recorded = True
        load_config.cache_clear()
        request.app.state.config = cfg
        return get_identity(request)


__all__ = ["configure_analytics", "router", "stop_analytics"]
