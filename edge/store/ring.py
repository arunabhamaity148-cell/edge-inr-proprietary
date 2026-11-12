"""EDGE/INR High-Performance NumPy Ring Buffer.

Blueprint §1.4 Memory Doctrine:
- O(1) zero-allocation push.
- float32 storage for features and bars.
- Slicing tail() without copying the full buffer.
"""

import numpy as np


class Ring:
    """Circular ring buffer for zero-allocation rolling window feature calculation."""

    __slots__ = ("buf", "n", "i", "full")

    def __init__(self, cols: int, cap: int):
        self.buf: np.ndarray = np.empty((cap, cols), dtype=np.float32)
        self.n: int = 0
        self.i: int = 0
        self.full: bool = False

    def push(self, row: np.ndarray | list[float]) -> None:
        """O(1) push of a single row into circular buffer."""
        self.buf[self.i] = row
        self.i = (self.i + 1) % self.buf.shape[0]
        if self.i == 0:
            self.full = True
        self.n = min(self.n + 1, self.buf.shape[0])

    def tail(self, k: int) -> np.ndarray:
        """Return the newest k rows, newest row last. Zero copy of full buffer."""
        n = min(k, self.n)
        if n == 0:
            return np.empty((0, self.buf.shape[1]), dtype=np.float32)
        start = (self.i - n) % self.buf.shape[0]
        idx = (start + np.arange(n)) % self.buf.shape[0]
        return self.buf[idx]

    def latest(self) -> np.ndarray | None:
        """Return the single most recent row or None if empty."""
        if self.n == 0:
            return None
        latest_idx = (self.i - 1) % self.buf.shape[0]
        return self.buf[latest_idx]

    def __len__(self) -> int:
        return self.n
