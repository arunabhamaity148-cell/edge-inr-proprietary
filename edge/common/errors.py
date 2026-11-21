"""EDGE/INR Fail-Closed Error Handling Subsystem.

Implements fail-closed decorators, Sentinel types, and system exceptions.
Guarantees Axiom A3: Any failure mode is 'NO_SIGNAL', never 'SIGNAL ANYWAY'.
"""

import inspect
import logging
import sys
import traceback
from collections.abc import Callable
from functools import wraps
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])

logger = logging.getLogger("edge.fail_closed")

# Sentinel representing an explicit 'NO_SIGNAL' state
NO_SIGNAL: None = None


class EdgeException(Exception):
    """Base class for all proprietary EDGE/INR runtime exceptions."""


class FeedStaleError(EdgeException):
    """Raised when tick or bar feed age exceeds stale tolerance (>60s)."""


class ClockSkewError(EdgeException):
    """Raised when exchange-to-local clock skew exceeds 1.5 seconds."""


class VetoException(EdgeException):
    """Raised when a veto gate fails unrecoverably."""


class DatabaseError(EdgeException):
    """Raised when SQLite journal or write fails."""


class NatsTransportError(EdgeException):
    """Raised when inter-process NATS communication breaks."""


class OverloadVetoError(EdgeException):
    """Raised when strategist candidate queue depth exceeds 50."""


def fail_closed(
    default_return: Any = NO_SIGNAL,
    log_level: int = logging.ERROR,
    reraise: bool = False,
) -> Callable[[F], F]:
    """Decorator ensuring fail-closed safety on critical execution paths.

    If an unexpected exception is raised:
    1. The error and traceback are captured and logged.
    2. If reraise=False, execution swallows the crash and returns default_return (NO_SIGNAL).
    """

    def decorator(func: F) -> F:
        if inspect.iscoroutinefunction(func):

            @wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                try:
                    return await func(*args, **kwargs)
                except Exception as exc:
                    exc_type, exc_val, exc_tb = sys.exc_info()
                    tb_str = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
                    logger.log(
                        log_level,
                        f"[FAIL_CLOSED] Exception in async '{func.__qualname__}': {exc}\n{tb_str}",
                    )
                    if reraise:
                        raise
                    return default_return

            return async_wrapper  # type: ignore[return-value]
        else:

            @wraps(func)
            def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
                try:
                    return func(*args, **kwargs)
                except Exception as exc:
                    exc_type, exc_val, exc_tb = sys.exc_info()
                    tb_str = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
                    logger.log(
                        log_level,
                        f"[FAIL_CLOSED] Exception in sync '{func.__qualname__}': {exc}\n{tb_str}",
                    )
                    if reraise:
                        raise
                    return default_return

            return sync_wrapper  # type: ignore[return-value]

    return decorator
