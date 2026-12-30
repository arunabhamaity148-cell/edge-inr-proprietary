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
