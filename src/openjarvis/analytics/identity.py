"""Anonymous identity for external analytics — disabled stub.

Always returns empty string and disabled status without writing to disk.
"""

from __future__ import annotations

from pathlib import Path

from openjarvis.core.config import AnalyticsConfig


def get_or_create_anon_id(path: Path | str) -> str:
    """Return empty string; no anonymous ID generated or persisted."""
    return ""


def reset_anon_id(path: Path | str) -> str:
    """Delete the persisted ID if it exists and return empty string."""
    p = Path(path)
    if p.exists():
        p.unlink()
    return ""


def is_analytics_enabled(cfg: AnalyticsConfig) -> bool:
    """Return False; external analytics is permanently disabled."""
    return False
