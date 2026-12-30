"""Heartbeat status helpers. Status is advisory; callers must not crash on lag."""

from __future__ import annotations


def status_from_lag(lag_ms: int, stale_ms: int) -> str:
    """Return OK when lag is within the stale budget, otherwise DEGRADED."""
    try:
        lag = int(lag_ms)
        limit = int(stale_ms)
    except (TypeError, ValueError):
        return "DEGRADED"
    if limit <= 0:
        return "DEGRADED"
    return "OK" if lag <= limit else "DEGRADED"
