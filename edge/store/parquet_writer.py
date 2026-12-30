"""EDGE/INR Lightweight Parquet Daily Shard Writer.

Blueprint §1.3, §1.4, §5.3:
- Path structure: data/parquet/{venue}/{symbol}/{yyyy}/{mmdd}.parquet
- float32 compression, partition by venue/symbol/day.
- Daily rollover and batch flushing with zero memory leak.
"""

import json
import logging
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from edge.common.logger import register_exit_hook, unregister_exit_hook

logger = logging.getLogger("edge.parquet")

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
    HAVE_PYARROW = True
except ImportError:
    HAVE_PYARROW = False

HAVE_POLARS = False
pl: Any = None
if not HAVE_PYARROW:
    try:
        import polars as pl  # type: ignore[no-redef]
        HAVE_POLARS = True
    except ImportError:
        HAVE_POLARS = False

DEFAULT_PARQUET_DIR = Path("/var/lib/edge/parquet")
_WARN_INTERVAL_S = 60.0


def resolve_parquet_base_dir(explicit: str | Path | None = None) -> Path:
    """Resolve an absolute parquet root. Never depends on the process CWD."""
    if explicit is not None and str(explicit).strip():
        return Path(explicit).expanduser().resolve()
    env = os.getenv("EDGE_PARQUET_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return DEFAULT_PARQUET_DIR


class ParquetDailyWriter:
    """Buffers bars/ticks in memory and writes daily float32 parquet shards."""

    def __init__(
        self,
        base_dir: str | Path | None = None,
        batch_size: int = 1000,
        max_buffer_rows: int = 5000,
    ):
        self.base_dir = resolve_parquet_base_dir(base_dir)
        self._last_warn_ts = 0.0
        self._writes_disabled = False
        self.batch_size = batch_size
        self.max_buffer_rows = max(1, int(max_buffer_rows))
        self._buffers: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
        self._writers: dict[tuple[str, str, str, str], Any] = {}
        self._part_seq: int = 0
        self._lock = threading.Lock()
        register_exit_hook(self.close)

    def _get_shard_path(self, venue: str, symbol: str, dt: datetime, timeframe: str = "1m") -> Path:
        """Construct deterministic shard path: data/parquet/{venue}/{symbol}/{timeframe}/{yyyy}/{mmdd}.parquet."""
        yyyy = dt.strftime("%Y")
        mmdd = dt.strftime("%m%d")
        tf = (timeframe or "1m").lower()
        dest_dir = self.base_dir / venue.lower() / symbol.upper() / tf / yyyy
        dest_dir.mkdir(parents=True, exist_ok=True)
        return dest_dir / f"{mmdd}.parquet"

    def _warn_write_failure(self, exc: BaseException) -> None:
        now = time.time()
        if (now - self._last_warn_ts) >= _WARN_INTERVAL_S:
            self._last_warn_ts = now
            logger.warning(
                "[PARQUET] Write failed under %s (%s). Ingest continues; parquet persistence is paused until the directory is writable.",
                self.base_dir,
                exc,
            )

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

    def pending_rows_count(self) -> int:
        """Return total buffered bar rows across all partitions."""
        with self._lock:
            return sum(len(rows) for rows in self._buffers.values())

    def flush(self, key: tuple[str, str, str, str] | None = None) -> None:
        """Flush buffer(s) to parquet on disk."""
        with self._lock:
            self._flush_locked(key)

    def _next_chunk_path(self, shard_path: Path) -> Path:
        """Return shard_path if unused, else a collision-free lightweight part file path."""
        if not shard_path.exists():
            return shard_path
        while True:
            seq = self._part_seq
            self._part_seq += 1
            candidate = shard_path.parent / f"{shard_path.stem}_part_{int(time.time() * 1000)}_{seq}.parquet"
            if not candidate.exists():
                return candidate

    def _flush_locked(self, key: tuple[str, str, str, str] | None = None) -> None:
        """Flush buffer(s) to parquet on disk (caller holds self._lock)."""
        keys_to_flush = [key] if key else list(self._buffers.keys())

        for k in keys_to_flush:
            rows = self._buffers.get(k, [])
            if not rows:
                continue

            venue, symbol, tf, day_key = k
            dt = datetime.strptime(day_key, "%Y%m%d").replace(tzinfo=UTC)
            if self._writes_disabled:
                continue
            try:
                shard_path = self._get_shard_path(venue, symbol, dt, timeframe=tf)
            except OSError as exc:
                self._writes_disabled = True
                self._warn_write_failure(exc)
                continue

            try:
                self._write_rows(shard_path, rows)
            except OSError as exc:
                self._writes_disabled = True
                self._warn_write_failure(exc)
                continue

            today_key = datetime.now(UTC).strftime("%Y%m%d")
            if day_key != today_key:
                self._buffers.pop(k, None)
            else:
                self._buffers[k] = []
            logger.debug(f"[PARQUET] Flushed {len(rows)} records to {shard_path}")

    def _write_rows(self, shard_path: Path, rows: list[dict[str, Any]]) -> None:
        """Write one buffered partition. Raises OSError to the fail-soft flush path."""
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
            target_path = self._next_chunk_path(shard_path)
            writer = pq.ParquetWriter(target_path, schema=schema, compression="zstd")
            try:
                writer.write_table(table)
            finally:
                writer.close()
            return
        if HAVE_POLARS:
            polars_mod = pl
            if polars_mod is None:
                import polars as polars_mod
            df = polars_mod.DataFrame(rows).with_columns([
                polars_mod.col("ts").cast(polars_mod.Int64),
                polars_mod.col("timeframe").cast(polars_mod.Utf8),
                polars_mod.col("open").cast(polars_mod.Float32),
                polars_mod.col("high").cast(polars_mod.Float32),
                polars_mod.col("low").cast(polars_mod.Float32),
                polars_mod.col("close").cast(polars_mod.Float32),
                polars_mod.col("volume").cast(polars_mod.Float32),
                polars_mod.col("stale").cast(polars_mod.Boolean),
            ])
            df.write_parquet(self._next_chunk_path(shard_path), compression="zstd")
            return
        alt_path = shard_path.with_suffix(".jsonl")
        with open(alt_path, "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, default=float) + "\n")

    def flush_all(self) -> None:
        """Flush all pending partitions."""
        self.flush(None)

    def close(self) -> None:
        """Flush and close all open Parquet writers (P1-42)."""
        unregister_exit_hook(self.close)
        with self._lock:
            self._flush_locked(None)
            for w in self._writers.values():
                try:
                    w.close()
                except Exception as exc:
                    _ = exc
            self._writers.clear()
