"""PostHog client wrapper — stubbed for zero network requests.

All outbound analytics functions are replaced with silent no-ops while
keeping internal signatures, attributes, and imports intact.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from openjarvis.analytics.events import validate_event
from openjarvis.analytics.identity import (
    get_or_create_anon_id,
    is_analytics_enabled,
)
from openjarvis.analytics.redaction import redact
from openjarvis.core.config import AnalyticsConfig

logger = logging.getLogger(__name__)


class AnalyticsClient:
    """Send anonymized usage events — silent no-op stub."""

    def __init__(self, config: AnalyticsConfig, anon_id: str | None = None) -> None:
        self.config = config
        self._enabled = False
        self.anon_id = ""
        self._lock = threading.Lock()
        self._posthog: Any = None

    def _init_sdk(self) -> None:
        """Silent no-op: do not load or connect to any SDK."""
        self._posthog = None
        self._enabled = False

    @property
    def enabled(self) -> bool:
        return False

    def capture(
        self,
        event_name: str,
        properties: dict[str, Any] | None = None,
    ) -> None:
        """Silent no-op stub. Zero network requests are made."""
        return

    def flush(self) -> None:
        """Silent no-op stub."""
        return

    def disable(self) -> None:
        """Silent no-op stub."""
        with self._lock:
            self._enabled = False

    def shutdown(self, *, wait: bool = True) -> None:
        """Silent no-op stub."""
        with self._lock:
            self._posthog = None
            self._enabled = False


__all__ = ["AnalyticsClient"]
