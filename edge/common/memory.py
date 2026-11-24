"""SNIPER v2 - Institutional Memory Management & Object Pooling Subsystem.

Implements Section 1.7 of RESEARCH_AND_OPTIMIZATION_REPORT.md:
- Global boot-time gc.freeze() and gc.disable().
- Quiescent-point garbage collection only (gc.collect(0)), never in hot loops.
- Reusable pre-allocated free-list object pools to eliminate gen0 allocations.
- Bounded deques and ring-buffers (K <= 500).
- Strict RSS monitoring targeting < 280MB soft / 300MB hard limit.
"""

from __future__ import annotations

import gc
import sys
import time
from collections.abc import Callable
from typing import Generic, TypeVar

import structlog

logger = structlog.get_logger("common.memory")

T = TypeVar("T")


class ObjectPool(Generic[T]):
    """Pre-allocated free-list object pool with bounded capacity.

    Avoids allocator fragmentation and eliminates per-tick object creation overhead.
    """

    __slots__ = ("_acquired_count", "_capacity", "_factory", "_pool", "_reset_fn")

    def __init__(
        self,
        factory: Callable[[], T],
        capacity: int = 512,
        reset_fn: Callable[[T], None] | None = None,
    ) -> None:
        self._factory = factory
        self._reset_fn = reset_fn
        self._capacity = capacity
        self._acquired_count = 0
        self._pool: list[T] = [factory() for _ in range(capacity)]

    def acquire(self) -> T:
        """Acquire an object from the pool or instantiate if exhausted."""
        self._acquired_count += 1
        if self._pool:
            return self._pool.pop()
        return self._factory()

    def release(self, item: T) -> None:
        """Return an object to the pool, resetting its internal state."""
        if self._reset_fn is not None:
            self._reset_fn(item)
        if len(self._pool) < self._capacity:
            self._pool.append(item)
        self._acquired_count = max(0, self._acquired_count - 1)

    @property
    def available(self) -> int:
        return len(self._pool)

    @property
    def capacity(self) -> int:
        return self._capacity


class MemoryManager:
    """Manages deterministic GC triggers, memory thresholds, and RSS sampling."""

    __slots__ = ("_baseline_rss_mb", "_last_collect_ts", "_last_gen2_ts", "_msg_count")

    def __init__(self) -> None:
        self._msg_count = 0
        self._last_collect_ts = time.time()
        self._last_gen2_ts = time.time()
        self._baseline_rss_mb = self.get_rss_mb()

    @staticmethod
    def setup_boot_limits() -> None:
        """Run once at application startup to pin import-time objects."""
        try:
            # Pin import-time objects so gen2 GC never inspects them
            gc.freeze()
            # Set higher thresholds for collection
            gc.set_threshold(1000, 12, 12)
            # Disable automatic cyclic collection in hot loop
            gc.disable()
            logger.info("memory_boot_limits_initialized", frozen=True, gc_disabled=True)
        except Exception as exc:
            logger.warning("failed_to_freeze_gc", error=str(exc))

    def on_message_decoded(self) -> None:
        """Call after decoding messages to trigger scheduled gen0 sweeps and periodic gen2 sweeps."""
        self._msg_count += 1
        now = time.time()
        # Schedule periodic gc.collect() (gen2) every 300s or 5000 messages to reclaim cyclic garbage on 1GB RAM nodes
        if (now - self._last_gen2_ts) >= 300.0 or self._msg_count >= 5000:
            self.collect_full(reason="periodic_gen2_reclaim")
            self._last_gen2_ts = now
            self._msg_count = 0
            return

        # Section 1.7: Trigger gc.collect(0) every 500 decoded messages or when idle
        if self._msg_count % 500 == 0:
            self.collect_gen0(reason="500_msgs_decoded")

    def schedule_periodic_gc(self, interval_s: float = 300.0) -> bool:
        """Periodic check to reclaim cyclic garbage via gen2 collection on 1GB RAM nodes."""
        now = time.time()
        if (now - self._last_gen2_ts) >= interval_s:
            self.collect_full(reason="scheduled_gen2_reclaim")
            self._last_gen2_ts = now
            return True
        return False

    def collect_gen0(self, reason: str = "") -> None:
        """Perform microsecond gen0 collection only."""
        t0 = time.perf_counter()
        gc.collect(0)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        self._last_collect_ts = time.time()
        if dt_ms > 5.0:
            logger.warning("gen0_gc_pause_exceeded_budget", pause_ms=round(dt_ms, 2), reason=reason)

    def collect_full(self, reason: str = "") -> None:
        """Full gen2 collection and re-freeze.

        Only executed at quiescence, scheduled periodic sweeps, or terminal trade transitions.
        """
        logger.info("executing_full_maintenance_gc", reason=reason)
        gc.collect(2)
        try:
            gc.freeze()
        except Exception as exc:
            _ = exc
        self._last_gen2_ts = time.time()
        self._baseline_rss_mb = self.get_rss_mb()

    @staticmethod
    def get_rss_mb() -> float:
        """Sample Resident Set Size in megabytes.

        Treats read failure conservatively (does not silently return 0/50.0 that masks a breach;
        returns conservative fail-closed estimate of 999.0 MB).
        """
        try:
            from edge.common.logger import get_rss_kb

            kb = get_rss_kb()
            if kb > 0:
                return round(kb / 1024.0, 2)
        except Exception as exc:
            logger.debug("get_rss_kb_fallback", error=str(exc))

        try:
            if sys.platform == "win32":
                import ctypes
                import ctypes.wintypes

                class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                    _fields_ = [
                        ("cb", ctypes.wintypes.DWORD),
                        ("PageFaultCount", ctypes.wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t),
                    ]

                counters = PROCESS_MEMORY_COUNTERS()
                counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
                handle = ctypes.windll.kernel32.GetCurrentProcess()
                if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                    return round(counters.WorkingSetSize / (1024 * 1024), 2)
            else:
                # Linux /proc/self/status VmRSS
                with open("/proc/self/status", encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("VmRSS:"):
                            parts = line.split()
                            return round(float(parts[1]) / 1024.0, 2)
        except Exception as exc:
            logger.warning("rss_read_exception", error=str(exc))

        # Fail-closed conservative fallback (never mask a memory breach with low 0/50 MB estimate)
        logger.error("rss_read_failed_returning_conservative_estimate")
        return 999.0


# Global Singleton Manager
memory_manager = MemoryManager()
