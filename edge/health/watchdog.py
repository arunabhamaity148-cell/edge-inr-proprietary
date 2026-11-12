"""EDGE/INR System Watchdog (Process P9).

Blueprint §1.1, §1.4, §1.6, §4.2:
- Independent monitoring path on VPS-B.
- Heartbeat Monitor: Triggers global kill-switch if any critical process lapses >90 seconds.
- Memory Sentinel: Monitors process RSS against 800 MB / MemoryMax thresholds.
- Emergency Control: Emits Kill structs over edge.cmd.killswitch.
"""

import asyncio
import logging
import time
from typing import Any, Callable, Coroutine

from edge.bus.schemas import Heartbeat, Kill
from edge.bus.subjects import SUBJECT_CMD_KILLSWITCH, SUBJECT_HEALTH_BEAT, SUBJECT_HEALTH_DEGRADED
from edge.common.logger import get_rss_kb

logger = logging.getLogger("edge.health.watchdog")


class Watchdog:
    """Supervises process heartbeats, memory usage, and triggers fail-safe kill-switches."""

    HEARTBEAT_TIMEOUT_S = 90.0  # Blueprint §4.2: heartbeat gap > 90s forces kill
    MEMORY_CRITICAL_KB = 800 * 1024  # 800 MB RSS ceiling

    CRITICAL_PROCESSES = [
        "P1:ingest.binance",
        "P2:ingest.coindcx",
        "P3:features",
        "P4:strategist",
        "P7:veto",
    ]

    def __init__(
        self,
        emit_kill_cb: Callable[[Kill], Coroutine[Any, Any, None]] | None = None,
        check_interval_s: float = 10.0,
    ):
        self.emit_kill_cb = emit_kill_cb
        self.check_interval_s = check_interval_s
        self._last_heartbeat: dict[str, float] = {}
        self._kill_active: bool = False
        self._running: bool = False

    def record_heartbeat(self, beat: Heartbeat) -> None:
        """Record received heartbeat timestamp and check process memory."""
        now = time.time()
        self._last_heartbeat[beat.proc] = now

        if beat.rss_kb > self.MEMORY_CRITICAL_KB:
            logger.critical(
                f"[WATCHDOG_OOM] Process {beat.proc} RSS ({beat.rss_kb} KB) "
                f"breached 800 MB ceiling. Activating killswitch."
            )
            asyncio.create_task(self._trigger_kill(f"OOM_BREACH_{beat.proc}_{beat.rss_kb}KB"))

    async def _trigger_kill(self, reason: str) -> None:
        """Emit emergency kill-switch command."""
        self._kill_active = True
        kill = Kill(
            state=True,
            reason=reason,
            actor="watchdog",
            ts=int(time.time() * 1000),
        )
        logger.critical(f"[WATCHDOG_KILL] Global kill activated: {reason}")
        if self.emit_kill_cb:
            await self.emit_kill_cb(kill)

    async def run(self) -> None:
        """Periodic supervisor loop checking heartbeat timeouts and local RSS."""
        self._running = True
        logger.info("[WATCHDOG] Supervisor loop started.")

        while self._running:
            await asyncio.sleep(self.check_interval_s)
            now = time.time()

            # 1. Local watchdog memory check
            local_rss = get_rss_kb()
            if local_rss > self.MEMORY_CRITICAL_KB:
                await self._trigger_kill(f"WATCHDOG_LOCAL_OOM_{local_rss}KB")

            # 2. Check heartbeat gaps for running critical services
            for proc, last_ts in list(self._last_heartbeat.items()):
                gap = now - last_ts
                if gap > self.HEARTBEAT_TIMEOUT_S and not self._kill_active:
                    logger.critical(
                        f"[WATCHDOG_GAP] Heartbeat gap of {gap:.1f}s detected "
                        f"on critical service '{proc}' (>90s). Triggering emergency kill."
                    )
                    await self._trigger_kill(f"HEARTBEAT_GAP_{proc}_{gap:.1f}S")

    def stop(self) -> None:
        self._running = False
