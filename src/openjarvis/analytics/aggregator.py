"""Per-session aggregator — silent no-op stub.

Stubbed to avoid background flusher threads and event emission while
keeping all class signatures and interfaces intact.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from openjarvis.analytics.client import AnalyticsClient

logger = logging.getLogger(__name__)

_IDLE_TIMEOUT_S = 300
_FLUSHER_TICK_S = 30


@dataclass(slots=True)
class _SessionStats:
    started_at: float = field(default_factory=time.time)
    last_activity: float = field(default_factory=time.time)
    inference_count: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    tool_count: int = 0
    error_count: int = 0
    latencies_ms: list[float] = field(default_factory=list)
    models: set[str] = field(default_factory=set)
    tools: set[str] = field(default_factory=set)
    engines: set[str] = field(default_factory=set)


def _percentile(values: list[float], pct: float) -> float:
    return 0.0


class SessionAggregator:
    """Buffers per-session counts — silent no-op stub."""

    def __init__(
        self,
        client: "AnalyticsClient",
        *,
        idle_timeout_s: float = _IDLE_TIMEOUT_S,
        flusher_tick_s: float = _FLUSHER_TICK_S,
    ) -> None:
        self.client = client
        self.idle_timeout_s = idle_timeout_s
        self._sessions: dict[str, _SessionStats] = {}
        self._lock = threading.Lock()
        self._shutdown = threading.Event()

    def record_inference(
        self,
        session_id: str,
        *,
        tokens_in: int = 0,
        tokens_out: int = 0,
        latency_ms: float = 0.0,
        model_hash: str = "",
        engine: str = "",
    ) -> None:
        pass

    def record_tool(self, session_id: str, *, tool_name: str = "") -> None:
        pass

    def record_error(self, session_id: str) -> None:
        pass

    def end_session(self, session_id: str) -> None:
        pass

    def _emit(self, stats: _SessionStats) -> None:
        pass

    def _flush_idle_loop(self, tick_s: float) -> None:
        pass

    def shutdown(self) -> None:
        self._shutdown.set()


__all__ = ["SessionAggregator"]
