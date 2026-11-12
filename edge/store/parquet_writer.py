"""EDGE/INR Lightweight Parquet Daily Shard Writer.

Blueprint §1.3, §1.4, §5.3:
- Path structure: data/parquet/{venue}/{symbol}/{yyyy}/{mmdd}.parquet
- float32 compression, partition by venue/symbol/day.
- Daily rollover and batch flushing with zero memory leak.
"""

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from typing import Any
import numpy as np

logger = logging.getLogger("edge.parquet")

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
    HAVE_PYARROW = True
except ImportError:
    HAVE_PYARROW = False

try:
    import polars as pl
    HAVE_POLARS = True
except ImportError:
    HAVE_POLARS = False


class ParquetDailyWriter:
    """Buffers bars/ticks in memory and writes daily float32 parquet shards."""

    def __init__(self, base_dir: str | Path = "data/parquet", batch_size: int = 1000):
        self.base_dir = Path(base_dir)
        self.batch_size = batch_size
        self._buffers: dict[tuple[str, str, str], list[dict[str, Any]]] = {}

    def _get_shard_path(self, venue: str, symbol: str, dt: datetime) -> Path:
        """Construct deterministic shard path: data/parquet/{venue}/{symbol}/{yyyy}/{mmdd}.parquet."""
        yyyy = dt.strftime("%Y")
        mmdd = dt.strftime("%m%d")
        dest_dir = self.base_dir / venue.lower() / symbol.upper() / yyyy
        dest_dir.mkdir(parents=True, exist_ok=True)
        return dest_dir / f"{mmdd}.parquet"

    def write_bar(
        self,
        venue: str,
        symbol: str,
        ts_utc_ms: int,
        open_: float,
        high: float,
        low: float,
        close: float,
        volume: float,
        stale: bool = False,
    ) -> None:
        """Buffer a single OHLCV bar into its daily partition."""
        dt = datetime.fromtimestamp(ts_utc_ms / 1000.0, tz=timezone.utc)
        day_key = dt.strftime("%Y%m%d")
        key = (venue.lower(), symbol.upper(), day_key)

        if key not in self._buffers:
            self._buffers[key] = []

        row = {
            "ts": int(ts_utc_ms),
            "open": np.float32(open_),
            "high": np.float32(high),
            "low": np.float32(low),
            "close": np.float32(close),
            "volume": np.float32(volume),
            "stale": bool(stale),
        }
        self._buffers[key].append(row)

        if len(self._buffers[key]) >= self.batch_size:
            self.flush(key)

    def flush(self, key: tuple[str, str, str] | None = None) -> None:
        """Flush buffer(s) to parquet on disk."""
        keys_to_flush = [key] if key else list(self._buffers.keys())

        for k in keys_to_flush:
            rows = self._buffers.get(k, [])
            if not rows:
                continue

            venue, symbol, day_key = k
            dt = datetime.strptime(day_key, "%Y%m%d").replace(tzinfo=timezone.utc)
            shard_path = self._get_shard_path(venue, symbol, dt)

            if HAVE_PYARROW:
                schema = pa.schema([
                    ("ts", pa.int64()),
                    ("open", pa.float32()),
                    ("high", pa.float32()),
                    ("low", pa.float32()),
                    ("close", pa.float32()),
                    ("volume", pa.float32()),
                    ("stale", pa.bool_()),
                ])
                table = pa.Table.from_pylist(rows, schema=schema)
                if shard_path.exists():
                    existing = pq.read_table(shard_path)
                    table = pa.concat_tables([existing, table])
                pq.write_table(table, shard_path, compression="zstd")
            elif HAVE_POLARS:
                df = pl.DataFrame(rows).with_columns([
                    pl.col("ts").cast(pl.Int64),
                    pl.col("open").cast(pl.Float32),
                    pl.col("high").cast(pl.Float32),
                    pl.col("low").cast(pl.Float32),
                    pl.col("close").cast(pl.Float32),
                    pl.col("volume").cast(pl.Float32),
                    pl.col("stale").cast(pl.Boolean),
                ])
                if shard_path.exists():
                    existing = pl.read_parquet(shard_path)
                    df = pl.concat([existing, df])
                df.write_parquet(shard_path, compression="zstd")
            else:
                # Standalone fallback if neither is loaded: append JSONL representation
                alt_path = shard_path.with_suffix(".jsonl")
                with open(alt_path, "a", encoding="utf-8") as f:
                    for r in rows:
                        f.write(json.dumps(r) + "\n")

            self._buffers[k] = []
            logger.debug(f"[PARQUET] Flushed {len(rows)} records to {shard_path}")

    def flush_all(self) -> None:
        """Flush all pending partitions."""
        self.flush(None)
