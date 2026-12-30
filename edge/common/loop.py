"""EDGE/INR Event Loop Policy Initialization.

Blueprint §5.3:
Configures uvloop on Linux/macOS and falls back gracefully to standard asyncio on Windows.

uvloop.install() is deprecated from Python 3.12. Setting the event-loop policy is the
supported equivalent and does not emit DeprecationWarning (pytest treats warnings as errors).
"""

from __future__ import annotations

import asyncio


def setup_event_loop() -> None:
    """Install the uvloop event-loop policy if available."""
    try:
        import uvloop

        asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
    except (ImportError, RuntimeError, AttributeError) as exc:
        _ = exc  # Fallback to standard asyncio on Windows or missing uvloop
