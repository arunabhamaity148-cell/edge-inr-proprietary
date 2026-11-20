"""EDGE/INR Event Loop Policy Initialization.

Blueprint §5.3:
Configures uvloop on Linux/macOS and falls back gracefully to standard asyncio on Windows.
"""


def setup_event_loop() -> None:
    """Install uvloop if available, falling back to standard asyncio on Windows."""
    try:
        import uvloop
        uvloop.install()
    except (ImportError, RuntimeError, AttributeError) as exc:
        _ = exc  # Fallback to standard asyncio on Windows
