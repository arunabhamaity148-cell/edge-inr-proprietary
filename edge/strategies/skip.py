"""Low-overhead skip callback used by S3/S5/S6 pre-candidate telemetry."""

from __future__ import annotations

from collections.abc import Callable

SkipCb = Callable[[str], None] | None


def note_skip(skip_cb: SkipCb, reason: str) -> None:
    """Record one reject reason when a caller supplied a counter callback."""
    if skip_cb is not None:
        skip_cb(reason)
