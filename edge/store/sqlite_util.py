"""SQLite helpers that always close connections.

`with sqlite3.connect(...) as conn` commits or rolls back, but it does not close
the connection. Long-running services that open a connection per write leak file
descriptors until GC. Use this helper for every short-lived sqlite3 connection.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

# Fallback only if config cannot be loaded. Live value comes from config/edge.yaml db.cache_size.
DEFAULT_SQLITE_CACHE_SIZE = -8000


def sqlite_cache_size() -> int:
    """Return the SQLite page-cache cap. `config/edge.yaml` `db.cache_size` is the source of truth."""
    try:
        from edge.config import load_config

        value = int(load_config().db.cache_size)
    except Exception:
        return DEFAULT_SQLITE_CACHE_SIZE
    if value == 0:
        return DEFAULT_SQLITE_CACHE_SIZE
    return value


@contextmanager
def sqlite_connection(*args: Any, **kwargs: Any) -> Iterator[sqlite3.Connection]:
    """Open a sqlite3 connection, commit on success, and always close it."""
    conn = sqlite3.connect(*args, **kwargs)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
