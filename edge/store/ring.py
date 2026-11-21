"""EDGE/INR High-Performance NumPy Ring Buffer.

Blueprint §1.4 Memory Doctrine & Quant Integrity:
- O(1) zero-allocation push.
- float32 storage for features and OHLCV.
- Parallel np.int64 storage for timestamps (P1-41: prevents float32 ms precision loss).
- Strict open_ts deduplication (P0-02, R3).
- Stale-bar rejection (P1-13).
- Gap detection and warm-up invalidation on missing candles (P1-13).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from edge.bus.schemas import Bar


class Ring:
    """Circular ring buffer with dual float32 data and int64 timestamp storage."""

    __slots__ = ("buf", "full", "gap_detected", "i", "n", "step_ms", "ts_buf")

    def __init__(self, cols: int, cap: int, step_ms: int = 0):
        self.buf: np.ndarray = np.empty((cap, cols), dtype=np.float32)
        self.ts_buf: np.ndarray = np.zeros(cap, dtype=np.int64)
        self.n: int = 0
        self.i: int = 0
        self.full: bool = False
        self.step_ms: int = step_ms
        self.gap_detected: bool = False

    def push(
        self,
        row: np.ndarray | list[float],
        ts: int | None = None,
        stale: bool = False,
    ) -> bool:
        """Push a row into circular buffer with deduplication and gap checking.

        Returns True if row was inserted, False if rejected as duplicate or stale.
        """
        if stale:
            return False

        # Extract timestamp if not passed explicitly
        in_ts: int | None = ts
        if in_ts is None and len(row) > 0:
            val = float(row[0])
            if val > 1e11:  # Likely millisecond epoch
                in_ts = int(val)

        # Strict open_ts deduplication (P0-02, R3)
        if self.n > 0 and in_ts is not None:
            last_ts = self.latest_ts()
            if last_ts is not None and in_ts <= last_ts:
                return False

            # Candle gap detection (P1-13)
            if last_ts is not None and self.step_ms > 0:
                gap = in_ts - last_ts
                if gap > int(self.step_ms * 1.5):
                    self.gap_detected = True

        self.buf[self.i] = row
        if in_ts is not None:
            self.ts_buf[self.i] = in_ts

        self.i = (self.i + 1) % self.buf.shape[0]
        if self.i == 0:
            self.full = True
        self.n = min(self.n + 1, self.buf.shape[0])
        return True

    def push_bar(self, bar: Bar, step_ms: int = 0) -> bool:
        """Convenience helper to push Bar with strict integrity checks."""
        if getattr(bar, "stale", False):
            return False
        if not getattr(bar, "is_closed", True):
            return False

        if step_ms > 0 and self.step_ms == 0:
            self.step_ms = step_ms

        row = np.array(
            [bar.open_ts, bar.open, bar.high, bar.low, bar.close, bar.volume],
            dtype=np.float32,
        )
        return self.push(row, ts=int(bar.open_ts), stale=getattr(bar, "stale", False))

    def tail(self, k: int) -> np.ndarray:
        """Return the newest k rows of float32 features/OHLCV, newest row last."""
        n = min(k, self.n)
        if n == 0:
            return np.empty((0, self.buf.shape[1]), dtype=np.float32)
        start = (self.i - n) % self.buf.shape[0]
        idx = (start + np.arange(n)) % self.buf.shape[0]
        return self.buf[idx]

    def tail_ts(self, k: int) -> np.ndarray:
        """Return the newest k 64-bit integer timestamps, newest row last."""
        n = min(k, self.n)
        if n == 0:
            return np.empty(0, dtype=np.int64)
        start = (self.i - n) % self.ts_buf.shape[0]
        idx = (start + np.arange(n)) % self.ts_buf.shape[0]
        return self.ts_buf[idx]

    def latest(self) -> np.ndarray | None:
        """Return the single most recent float32 row or None if empty."""
        if self.n == 0:
            return None
        latest_idx = (self.i - 1) % self.buf.shape[0]
        return self.buf[latest_idx]

    def latest_ts(self) -> int | None:
        """Return the single most recent 64-bit int timestamp or None if empty."""
        if self.n == 0:
            return None
        latest_idx = (self.i - 1) % self.ts_buf.shape[0]
        return int(self.ts_buf[latest_idx])

    def reset_gap(self) -> None:
        """Clear gap flag after warm-up invalidation."""
        self.gap_detected = False

    def __len__(self) -> int:
        return self.n
