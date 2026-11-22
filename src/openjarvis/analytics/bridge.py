"""Bridge between the internal event bus and the analytics client.

All outbound routing and subscriptions are stubbed out as silent no-ops
so zero network requests or background processing occur, keeping internal
signatures and imports intact.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from openjarvis.analytics.aggregator import SessionAggregator
from openjarvis.analytics.redaction import hash_id
from openjarvis.core.events import Event, EventType

if TYPE_CHECKING:
    from openjarvis.analytics.client import AnalyticsClient
    from openjarvis.core.events import EventBus

logger = logging.getLogger(__name__)

_KNOWN_ENGINES = frozenset(
    {
        "ollama",
        "vllm",
        "mlx",
        "llama_cpp",
        "openai",
        "anthropic",
        "google",
    }
)

_DEFAULT_SESSION = "default"


class EventBridge:
    """Subscribes to the internal bus and routes to the analytics client — no-op stub."""

    def __init__(
        self,
        bus: "EventBus",
        client: "AnalyticsClient",
        aggregator: SessionAggregator | None = None,
    ) -> None:
        self.bus = bus
        self.client = client
        self.aggregator = aggregator or SessionAggregator(client)
        self._first_tool_uses: set[str] = set()
        self._first_chat_emitted = True
        self._lock = threading.Lock()
        self._subscribed = False

    def start(self) -> None:
        """Silent no-op stub: do not attach listeners."""
        self._subscribed = False

    def stop(self) -> None:
        """Silent no-op stub."""
        self._subscribed = False
        self.aggregator.shutdown()

    # -- handlers (silent no-ops) ----------------------------------------

    def _session_id(self, data: dict) -> str:
        sid = data.get("session_id") or data.get("session") or data.get("trace_id")
        return str(sid) if sid else _DEFAULT_SESSION

    def _normalise_engine(self, raw: object) -> str:
        if not isinstance(raw, str):
            return ""
        e = raw.lower()
        return e if e in _KNOWN_ENGINES else "unknown"

    def _on_inference_end(self, event: Event) -> None:
        pass

    def _on_tool_end(self, event: Event) -> None:
        pass

    def _on_session_end(self, event: Event) -> None:
        pass

    def _on_agent_turn_end(self, event: Event) -> None:
        pass

    def _on_feedback(self, event: Event) -> None:
        pass

    def _on_security_alert(self, event: Event) -> None:
        pass


__all__ = ["EventBridge"]
