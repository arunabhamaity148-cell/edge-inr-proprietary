"""EDGE/INR Lightweight Parquet Daily Shard Writer.

Blueprint §1.3, §1.4, §5.3:
- Path structure: data/parquet/{venue}/{symbol}/{yyyy}/{mmdd}.parquet
- float32 compression, partition by venue/symbol/day.
- Daily rollover and batch flushing with zero memory leak.
"""

import json
import logging
import threading
import time
from datetime import UTC, datetime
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

    def __init__(self, base_dir: str | Path = "data/parquet", batch_size: int = 1000, max_buffer_rows: int = 5000):
        self.base_dir = Path(base_dir)
        self.batch_size = batch_size
        self.max_buffer_rows = max(1, int(max_buffer_rows))
        self._buffers: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
        self._writers: dict[tuple[str, str, str, str], Any] = {}
        self._lock = threading.Lock()

    def _get_shard_path(self, venue: str, symbol: str, dt: datetime, timeframe: str = "1m") -> Path:
        """Construct deterministic shard path: data/parquet/{venue}/{symbol}/{timeframe}/{yyyy}/{mmdd}.parquet."""
        yyyy = dt.strftime("%Y")
        mmdd = dt.strftime("%m%d")
        tf = (timeframe or "1m").lower()
        dest_dir = self.base_dir / venue.lower() / symbol.upper() / tf / yyyy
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
        timeframe: str = "1m",
    ) -> None:
        """Buffer a single OHLCV bar into its daily timeframe-isolated partition."""
        dt = datetime.fromtimestamp(ts_utc_ms / 1000.0, tz=UTC)
        day_key = dt.strftime("%Y%m%d")
        tf = (timeframe or "1m").lower()
        key = (venue.lower(), symbol.upper(), tf, day_key)

        with self._lock:
            # Close prior-day writers for this venue/symbol/timeframe on UTC rollover
            prior_keys = [
                ek for ek in list(self._writers.keys())
                if ek[0] == venue.lower() and ek[1] == symbol.upper() and ek[2] == tf and ek[3] != day_key
            ]
            for old_k in prior_keys:
                self._flush_locked(old_k)
                old_w = self._writers.pop(old_k, None)
                if old_w is not None:
                    try:
                        old_w.close()
                    except Exception as exc:
                        _ = exc

            if key not in self._buffers:
                self._buffers[key] = []

            row = {
                "ts": int(ts_utc_ms),
                "timeframe": tf,
                "open": np.float32(open_),
                "high": np.float32(high),
                "low": np.float32(low),
                "close": np.float32(close),
                "volume": np.float32(volume),
                "stale": bool(stale),
            }
            buf = self._buffers[key]
            buf.append(row)
            if len(buf) > self.max_buffer_rows:
                del buf[: len(buf) - self.max_buffer_rows]

            if len(buf) >= self.batch_size:
                self._flush_locked(key)

    def flush(self, key: tuple[str, str, str, str] | None = None) -> None:
        """Flush buffer(s) to parquet on disk."""
        with self._lock:
            self._flush_locked(key)

    def _flush_locked(self, key: tuple[str, str, str, str] | None = None) -> None:
        """Flush buffer(s) to parquet on disk (caller holds self._lock)."""
        keys_to_flush = [key] if key else list(self._buffers.keys())

        for k in keys_to_flush:
            rows = self._buffers.get(k, [])
            if not rows:
                continue

            venue, symbol, tf, day_key = k
            dt = datetime.strptime(day_key, "%Y%m%d").replace(tzinfo=UTC)
            shard_path = self._get_shard_path(venue, symbol, dt, timeframe=tf)

            if HAVE_PYARROW:
                schema = pa.schema([
                    ("ts", pa.int64()),
                    ("timeframe", pa.string()),
                    ("open", pa.float32()),
                    ("high", pa.float32()),
                    ("low", pa.float32()),
                    ("close", pa.float32()),
                    ("volume", pa.float32()),
                    ("stale", pa.bool_()),
                ])
                table = pa.Table.from_pylist(rows, schema=schema)
                # P1-42: Append row groups directly via ParquetWriter to avoid O(n^2) table rewrites
                writer = self._writers.get(k)
                if writer is None:
                    # Avoid overwriting existing same-day .parquet shards on restart
                    target_path = shard_path
                    if target_path.exists():
                        target_path = shard_path.parent / f"{shard_path.stem}_part_{int(time.time())}.parquet"
                    writer = pq.ParquetWriter(target_path, schema=schema, compression="zstd")
                    self._writers[k] = writer
                writer.write_table(table)
            elif HAVE_POLARS:
                df = pl.DataFrame(rows).with_columns([
                    pl.col("ts").cast(pl.Int64),
                    pl.col("timeframe").cast(pl.Utf8),
                    pl.col("open").cast(pl.Float32),
                    pl.col("high").cast(pl.Float32),
                    pl.col("low").cast(pl.Float32),
                    pl.col("close").cast(pl.Float32),
                    pl.col("volume").cast(pl.Float32),
                    pl.col("stale").cast(pl.Boolean),
                ])
                if shard_path.exists():
                    part_path = shard_path.parent / f"{shard_path.stem}_part_{int(time.time())}.parquet"
                    df.write_parquet(part_path, compression="zstd")
                else:
                    df.write_parquet(shard_path, compression="zstd")
            else:
                # Standalone fallback if neither is loaded: append JSONL representation
                alt_path = shard_path.with_suffix(".jsonl")
                with open(alt_path, "a", encoding="utf-8") as f:
                    for r in rows:
                        f.write(json.dumps(r, default=float) + "\n")

            self._buffers[k] = []
            logger.debug(f"[PARQUET] Flushed {len(rows)} records to {shard_path}")

    def flush_all(self) -> None:
        """Flush all pending partitions."""
        self.flush(None)

    def close(self) -> None:
        """Flush and close all open Parquet writers (P1-42)."""
        with self._lock:
            self._flush_locked(None)
            for w in self._writers.values():
                try:
                    w.close()
                except Exception as exc:
                    _ = exc
            self._writers.clear()
