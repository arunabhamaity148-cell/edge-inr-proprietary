"""EDGE/INR Storage Subsystem (lazy exports to avoid eager pyarrow/polars RAM bloat)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from edge.store.db import Database
    from edge.store.parquet_writer import ParquetDailyWriter
    from edge.store.ring import Ring

__all__ = ["Database", "ParquetDailyWriter", "Ring"]


def __getattr__(name: str):
    if name == "Database":
        from edge.store.db import Database
        return Database
    if name == "ParquetDailyWriter":
        from edge.store.parquet_writer import ParquetDailyWriter
        return ParquetDailyWriter
    if name == "Ring":
        from edge.store.ring import Ring
        return Ring
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
