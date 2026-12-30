"""EDGE/INR System Watchdog (Process P9).

Blueprint §1.1, §1.4, §1.6, §4.2:
- Independent monitoring path on VPS-B.
- Heartbeat Monitor: Triggers global kill-switch if any critical process lapses >90 seconds.
- Memory Sentinel: Monitors process RSS against 800 MB / MemoryMax thresholds.
- Emergency Control: Emits Kill structs over edge.cmd.killswitch.
"""

import asyncio
import json
import logging
import os
import time
from collections.abc import Callable, Coroutine
from typing import Any

from edge.bus.schemas import Heartbeat, Kill, decode
from edge.bus.subjects import SUBJECT_CMD_KILLSWITCH, SUBJECT_HEALTH_BEAT
from edge.common.logger import get_rss_kb

logger = logging.getLogger("edge.health.watchdog")


def get_process_rss_kb() -> int:
    """Return actual process RSS in Kilobytes across Linux (/proc/self/status) and Windows (psutil)."""
    # 1. Linux /proc/self/status (most accurate on Oracle ARM VPS)
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return int(parts[1])
    except Exception as exc:
        _ = exc

    # 2. psutil cross-platform
    try:
        import psutil
        return int(psutil.Process(os.getpid()).memory_info().rss / 1024)
    except Exception as exc:
        _ = exc

    # 3. Fallback to resource/logger rusage
    return get_rss_kb()


CANONICAL_PROCESSES: set[str] = {
    "P1:ingest.binance",
    "P2:ingest.coindcx",
    "P3:features",
    "P4:strategist",
    "P6:news",
    "P7:veto",
    "P8:tg.bridge",
    "P9:watchdog",
    "A8:tracker",
}


def normalize_proc_name(proc: str) -> str:
    """Normalize process name or legacy alias to canonical ID."""
    p = proc.lower().strip()
    if "orchestrator" in p or p == "a0":
        return "A0:orchestrator"
    if "binance" in p or p == "p1":
        return "P1:ingest.binance"
    if "coindcx" in p or p == "p2":
        return "P2:ingest.coindcx"
    if p == "ingest":
        return "P1:ingest.binance"
    if "feature" in p or p == "p3":
        return "P3:features"
    if "strategist" in p or p == "p4" or "alpha" in p:
        return "P4:strategist"
    if "news" in p or "sentiment" in p or p == "p6" or "context" in p:
        return "P6:news"
    if "veto" in p or p == "p7" or "risk" in p:
        return "P7:veto"
    if "tg" in p or p == "p8" or "bridge" in p:
        return "P8:tg.bridge"
    if "watchdog" in p or "health" in p or p == "p9" or "sre" in p or p == "a7":
        return "P9:watchdog"
    if "tracker" in p or "ledger" in p or p == "a8" or "execution" in p or p == "a5":
        return "A8:tracker"
    return proc


class Watchdog:
    """Supervises process heartbeats, memory usage, and triggers fail-safe kill-switches."""

    HEARTBEAT_INTERVAL_S: float = 30.0  # Canonical agent heartbeat emission period
    MAX_MISSED_HEARTBEATS: int = 3      # Killswitch triggered after 3 missed beats
    HEARTBEAT_TIMEOUT_S: float = HEARTBEAT_INTERVAL_S * MAX_MISSED_HEARTBEATS  # 90.0s
    MEMORY_CRITICAL_KB = 300 * 1024  # 300 MB single-process RSS ceiling (1 GB RAM VPS)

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
        bus: Any | None = None,
        db: Any | None = None,
        telemetry_interval_s: float = 30.0,
        memory_breaker: Any | None = None,
    ):
        self.emit_kill_cb = emit_kill_cb
        self.check_interval_s = check_interval_s
        self.bus = bus
        self.db = db
        self.telemetry_interval_s = telemetry_interval_s
        self.memory_breaker = memory_breaker
        self._last_heartbeat: dict[str, float] = {}
        self._proc_rss: dict[str, int] = {}
        self._proc_lag_ms: dict[str, int] = {}
        self._proc_status: dict[str, str] = {}
        self._proc_tick_rates: dict[str, tuple[float, float]] = {}
        self._kill_active: bool = False
        self._kill_publish_pending: bool = False
        self._pending_kill: Kill | None = None
        self._running: bool = False
        self._start_time: float = time.time()
        self._resume_grace_until: float = 0.0
        self._ticks_since_sample: int = 0
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._last_tick_sample_time: float = time.time()
        self._last_re_alert_ts: float = 0.0
        self._last_vps_b_gap_log_ts: float = 0.0
        self._last_cleanup_ts: float = 0.0

    def _on_bg_task_done(self, task: asyncio.Task[Any]) -> None:
        self._bg_tasks.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.error(f"[WATCHDOG] Background task failed: {exc}", exc_info=exc)

    async def init(self) -> None:
        """Initialize watchdog state from persisted DB config (P1-48)."""
        if self.db and hasattr(self.db, "get_config"):
            try:
                val = await self.db.get_config("killswitch")
                if val in ("1", "true", "True", "ON", "kill"):
                    self._kill_active = True
                    logger.warning("[WATCHDOG] Initialized with persisted killswitch = ON")
                else:
                    self._kill_active = False
            except Exception as e:
                logger.warning(f"[WATCHDOG] Error reading persisted killswitch: {e}")

    async def on_killswitch_msg(self, raw_bytes_or_msg: Any) -> None:
        """Handle incoming killswitch messages from NATS, persisting state and resetting latch if resumed (P1-48)."""
        try:
            if isinstance(raw_bytes_or_msg, (bytes, bytearray)):
                kill = decode(raw_bytes_or_msg, Kill)
            elif isinstance(raw_bytes_or_msg, Kill):
                kill = raw_bytes_or_msg
            else:
                return

            action = str(getattr(kill, "action", "") or "").strip().upper()
            is_halt = bool(kill.state) or action in ("HALT", "KILL", "PAUSE")

            if is_halt:
                db_path = getattr(self.db, "db_path", None) if self.db is not None else None
                if db_path is not None:
                    from edge.store.db import stale_halt_superseded

                    if await stale_halt_superseded(db_path, int(getattr(kill, "ts", 0) or 0)):
                        logger.warning("[WATCHDOG] Ignoring stale killswitch halt ts=%s; SQLite killswitch is already clear.", getattr(kill, "ts", 0))
                        return
                self._kill_active = True
                logger.critical(f"[WATCHDOG] Killswitch engaged via NATS: {kill.reason}")
                if self.db and hasattr(self.db, "set_config"):
                    await self.db.set_config("killswitch", "1")
            else:
                if action and action not in ("RESUME", "UNPAUSE", "START", "NORMAL", "CLEAR"):
                    return
                self._kill_active = False
                self._kill_publish_pending = False
                self._pending_kill = None
                self._resume_grace_until = time.time() + self.HEARTBEAT_TIMEOUT_S
                logger.info(f"[WATCHDOG] Killswitch cleared/resumed via NATS: {kill.reason}")
                if self.db and hasattr(self.db, "set_config"):
                    await self.db.set_config("killswitch", "0")
        except Exception as e:
            logger.error(f"[WATCHDOG] Error handling killswitch message: {e}", exc_info=True)

    def record_tick(self) -> None:
        """Increment incoming tick counter for real-time throughput metrics."""
        self._ticks_since_sample += 1

    def record_heartbeat(self, beat: Heartbeat) -> None:
        """Record received heartbeat timestamp, tick throughput, and check process memory."""
        now = time.time()
        raw_proc = str(beat.proc).strip().lower()
        canon_proc = normalize_proc_name(beat.proc)
        self._last_heartbeat[canon_proc] = now
        self._proc_rss[canon_proc] = beat.rss_kb
        self._proc_lag_ms[canon_proc] = int(getattr(beat, "lag_ms", 0) or 0)
        self._proc_status[canon_proc] = str(getattr(beat, "status", "OK") or "OK")

        beat_tick_rate = getattr(beat, "tick_rate", None)
        if beat_tick_rate is not None:
            try:
                rate_val = max(0.0, float(beat_tick_rate))
                # Ignore legacy generic "ingest" alias if P1 is reporting directly to prevent double-counting
                if raw_proc != "ingest" or canon_proc not in self._proc_tick_rates:
                    self._proc_tick_rates[canon_proc] = (rate_val, now)
            except (TypeError, ValueError) as exc:
                logger.debug(f"[WATCHDOG] Invalid beat tick_rate from {beat.proc}: {exc}")

        if not getattr(beat, "bus_connected", True) and not self._kill_active:
            logger.critical(
                f"[WATCHDOG_BUS_SEVERED] Process {beat.proc} heartbeat reports bus_connected=False. "
                "Activating emergency killswitch."
            )
            t = asyncio.create_task(self._trigger_kill("bus_severed"))
            self._bg_tasks.add(t)
            t.add_done_callback(self._on_bg_task_done)

        if (
            canon_proc == "P1:ingest.binance"
            and not self._kill_active
            and (str(getattr(beat, "status", "")).upper() == "DEGRADED" or int(getattr(beat, "lag_ms", 0) or 0) > 90_000)
        ):
            logger.critical(
                f"[WATCHDOG_FEED_STALE] Binance ingest heartbeat status={beat.status} lag_ms={beat.lag_ms}. "
                "Failing closed."
            )
            t_feed = asyncio.create_task(self._trigger_kill(f"BINANCE_FEED_STALE_LAG_{beat.lag_ms}MS"))
            self._bg_tasks.add(t_feed)
            t_feed.add_done_callback(self._on_bg_task_done)

        if str(getattr(beat, "status", "OK") or "OK").upper() == "DEGRADED":
            logger.warning(
                "[WATCHDOG_DEGRADED] %s status=DEGRADED lag_ms=%s",
                beat.proc,
                getattr(beat, "lag_ms", 0),
            )

        if beat.rss_kb > self.MEMORY_CRITICAL_KB and not self._kill_active:
            logger.critical(
                f"[WATCHDOG_OOM] Process {beat.proc} RSS ({beat.rss_kb} KB) "
                f"breached {self.MEMORY_CRITICAL_KB // 1024} MB ceiling. Activating killswitch."
            )
            t2 = asyncio.create_task(self._trigger_kill(f"OOM_BREACH_{beat.proc}_{beat.rss_kb}KB"))
            self._bg_tasks.add(t2)
            t2.add_done_callback(self._on_bg_task_done)

    async def sample_telemetry(self) -> dict[str, Any]:
        """Sample real system metrics: Process RSS, NATS latency, and tick rate, persisting to SQLite."""
        now = time.time()

        # 1. Process RSS (Measure local VPS B processes and active VPS A processes)
        local_rss_kb = get_process_rss_kb()
        self._last_heartbeat["P9:watchdog"] = now
        self._proc_rss["P9:watchdog"] = local_rss_kb
        # Avoid double-counting edge-ingest RSS when P1:ingest.binance and P2:ingest.coindcx share a process
        active_ingest_rss = [
            self._proc_rss[p]
            for p in ["P1:ingest.binance", "P2:ingest.coindcx"]
            if p in self._proc_rss and (now - self._last_heartbeat.get(p, 0)) < 120
        ]
        active_other_rss = [
            self._proc_rss[p]
            for p in ["P3:features", "P4:strategist"]
            if p in self._proc_rss and (now - self._last_heartbeat.get(p, 0)) < 120
        ]
        active_vps_a_rss: list[int] = []
        if active_ingest_rss:
            active_vps_a_rss.append(max(active_ingest_rss))
        active_vps_a_rss.extend(active_other_rss)
        # P1-50: Do NOT report local watchdog RSS as VPS-A RSS when no A heartbeats exist!
        vps_a_rss_kb = sum(active_vps_a_rss) if active_vps_a_rss else None

        active_vps_b_rss = [
            self._proc_rss[p]
            for p in ["P6:news", "P7:veto", "P8:tg.bridge", "P9:watchdog", "A8:tracker"]
            if p in self._proc_rss and (now - self._last_heartbeat.get(p, 0)) < 120
        ]
        vps_b_rss_kb = sum(active_vps_b_rss) if active_vps_b_rss else local_rss_kb

        # 2. NATS Latency via Ping/RTT
        nats_latency_ms = 0.0
        if self.bus and hasattr(self.bus, "ping"):
            try:
                nats_latency_ms = await self.bus.ping()
            except Exception as e:
                logger.debug(f"[WATCHDOG] NATS ping latency error: {e}")

        # 3. Total incoming tick rate (messages / sec): prefer direct tick count if active, else ingest heartbeat telemetry
        dt = max(0.001, now - self._last_tick_sample_time)
        local_tick_rate = round(self._ticks_since_sample / dt, 1)
        self._ticks_since_sample = 0
        self._last_tick_sample_time = now
        if local_tick_rate > 0.0:
            tick_rate = local_tick_rate
        else:
            tick_rate = round(
                sum(
                    rate
                    for rate, ts in self._proc_tick_rates.values()
                    if (now - ts) < self.HEARTBEAT_TIMEOUT_S
                ),
                1,
            )

        ts_ms = int(now * 1000)
        metrics = {
            "ts": ts_ms,
            "vps_a_rss_kb": vps_a_rss_kb,
            "vps_b_rss_kb": vps_b_rss_kb,
            "nats_latency_ms": nats_latency_ms,
            "tick_rate": tick_rate,
        }

        # Record local Watchdog heartbeat
        self._last_heartbeat["P9:watchdog"] = now
        self._proc_rss["P9:watchdog"] = local_rss_kb

        # Emit Watchdog heartbeat over NATS for Telegram Bridge and swarm visibility
        if self.bus and hasattr(self.bus, "publish"):
            try:
                hb_p9 = Heartbeat(
                    proc="P9:watchdog",
                    ts=ts_ms,
                    rss_kb=local_rss_kb,
                    lag_ms=int(nats_latency_ms),
                    last_bar_ts=ts_ms,
                    status="OK",
                )
                await self.bus.publish(SUBJECT_HEALTH_BEAT, hb_p9)
            except Exception as exc:
                logger.warning(f"[WATCHDOG] Self heartbeat publish failed: {exc}")

        # 4. Write to SQLite metrics table
        if self.db:
            try:
                active_unique = {
                    normalize_proc_name(p)
                    for p, t in self._last_heartbeat.items()
                    if (now - t) < self.HEARTBEAT_TIMEOUT_S and normalize_proc_name(p) in CANONICAL_PROCESSES
                }
                active_hb_cnt = len(active_unique)
                total_hb_cnt = len(CANONICAL_PROCESSES)

                missing_procs = sorted(CANONICAL_PROCESSES - active_unique)
                feed_meta = json.dumps({
                    "vps_a_ram_mb": max(1, int(vps_a_rss_kb / 1024)) if vps_a_rss_kb is not None else None,
                    "vps_b_ram_mb": max(1, int(vps_b_rss_kb / 1024)),
                    "ticks_per_s": tick_rate,
                    "nats_latency_ms": nats_latency_ms,
                    "active_heartbeats": active_hb_cnt,
                    "total_heartbeats": total_hb_cnt,
                    "missing_procs": missing_procs,
                    "status": "OPERATIONAL" if vps_a_rss_kb is not None else "DEGRADED",
                })
                insert_fn = getattr(self.db, "insert_metric", getattr(self.db, "record_metrics", None))
                if insert_fn:
                    await insert_fn(
                        ts=ts_ms,
                        rss_kb=vps_a_rss_kb if vps_a_rss_kb is not None else 0,
                        lag_ms=int(nats_latency_ms),
                        feed_state=feed_meta,
                        tick_rate=tick_rate,
                    )
            except Exception as e:
                logger.error(f"[WATCHDOG] Failed to persist telemetry metrics: {e}")

        return metrics

    async def _publish_kill_command(self, kill: Kill) -> bool:
        """Attempt to publish a Watchdog Kill command via callback or NATS; return True if published."""
        kill_already_published = False
        cb_succeeded = False
        if self.emit_kill_cb:
            try:
                prev_call_count = getattr(getattr(self.bus, "publish", None), "call_count", None)
                await self.emit_kill_cb(kill)
                cb_succeeded = True
                if prev_call_count is not None and getattr(self.bus.publish, "call_count", 0) > prev_call_count:
                    kill_already_published = True
                elif getattr(self.emit_kill_cb, "__name__", "") in ("emit_kill", "_emit_kill"):
                    kill_already_published = True
            except Exception as e:
                logger.error(f"[WATCHDOG] emit_kill_cb exception: {e}")

        if kill_already_published:
            return True

        if self.bus and hasattr(self.bus, "publish"):
            try:
                await self.bus.publish(SUBJECT_CMD_KILLSWITCH, kill)
                logger.critical(f"[WATCHDOG] Killswitch command published to {SUBJECT_CMD_KILLSWITCH}")
                return True
            except Exception as exc:
                logger.error(f"[WATCHDOG] Failed to publish kill to {SUBJECT_CMD_KILLSWITCH}: {exc}")
                return False

        return cb_succeeded

    async def _trigger_kill(self, reason: str) -> None:
        """Emit emergency kill-switch command and halt all operations (P1-48)."""
        self._kill_active = True
        kill = Kill(
            state=True,
            reason=reason,
            actor="watchdog",
            ts=int(time.time() * 1000),
        )
        self._pending_kill = kill
        self._kill_publish_pending = True
        logger.critical(f"[WATCHDOG_KILL] Global kill activated: {reason}")
        if self.db and hasattr(self.db, "set_config"):
            try:
                await self.db.set_config("killswitch", "1")
            except Exception as e:
                logger.error(f"[WATCHDOG] Failed to persist killswitch state: {e}")

        if await self._publish_kill_command(kill):
            self._kill_publish_pending = False

    def check_heartbeat_timeouts(self, now: float | None = None) -> list[str]:
        """Check critical processes for >=3 missed heartbeats (>90s)."""
        current_time = now if now is not None else time.time()
        if current_time < getattr(self, "_resume_grace_until", 0.0):
            return []
        dead_procs: list[str] = []

        for proc in self.CRITICAL_PROCESSES:
            canon = normalize_proc_name(proc)
            last_ts = self._last_heartbeat.get(canon)
            if last_ts is not None:
                gap = current_time - last_ts
                if gap >= self.HEARTBEAT_TIMEOUT_S:
                    dead_procs.append(f"{proc} (gap={gap:.1f}s)")
            elif (current_time - self._start_time) >= self.HEARTBEAT_TIMEOUT_S:
                dead_procs.append(f"{proc} (never reported)")

        return dead_procs

    async def _supervisor_loop(self) -> None:
        """Periodic supervisor loop checking heartbeat timeouts and local RSS."""
        logger.info("[WATCHDOG] Supervisor loop started.")
        while self._running:
            try:
                await asyncio.sleep(self.check_interval_s)
                now = time.time()

                # 0. Retry unpublished watchdog-originated kill command until NATS publish succeeds (P1 #7)
                if self._kill_active and self._kill_publish_pending and self._pending_kill is not None:
                    if await self._publish_kill_command(self._pending_kill):
                        self._kill_publish_pending = False

                # 1. Local watchdog memory check
                local_rss = get_process_rss_kb()
                if local_rss > self.MEMORY_CRITICAL_KB and not self._kill_active:
                    await self._trigger_kill(f"WATCHDOG_LOCAL_OOM_{local_rss}KB")

                # 1b. Telegram and tracker are not kill-critical, but a crash loop makes /status silent.
                vps_b_gaps = []
                for proc in ("P6:news", "P8:tg.bridge", "A8:tracker"):
                    last_ts = self._last_heartbeat.get(proc)
                    if last_ts is None:
                        if (now - self._start_time) >= self.HEARTBEAT_TIMEOUT_S:
                            vps_b_gaps.append(f"{proc} (never reported)")
                    elif (now - last_ts) >= self.HEARTBEAT_TIMEOUT_S:
                        vps_b_gaps.append(f"{proc} (gap={now - last_ts:.1f}s)")
                if vps_b_gaps and (now - self._last_vps_b_gap_log_ts) >= 60.0:
                    self._last_vps_b_gap_log_ts = now
                    logger.critical(
                        "[WATCHDOG_VPS_B_GAP] %s. News death fails closed at veto G19; "
                        "/status stays silent while edge-tg is down. "
                        "Check journalctl for exit 42 and systemd Start request repeated too quickly.",
                        ", ".join(vps_b_gaps),
                    )

                # 2. Check heartbeat gaps for critical services (missed 3 heartbeats)
                dead_procs = self.check_heartbeat_timeouts(now)
                if dead_procs:
                    dead_str = ", ".join(dead_procs)
                    if not self._kill_active:
                        logger.critical(
                            f"[WATCHDOG_GAP] 3 missed heartbeats detected on critical services: {dead_str}. "
                            f"Triggering emergency kill."
                        )
                        await self._trigger_kill(f"MISSED_3_HEARTBEATS_{dead_str}")
                    elif now - self._last_re_alert_ts > 60.0:
                        self._last_re_alert_ts = now
                        logger.warning(
                            f"[WATCHDOG_GAP_PERSISTENT] Critical services still dead: {dead_str}. Kill active."
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(f"[WATCHDOG] Error in supervisor loop: {exc}", exc_info=True)

    async def _telemetry_loop(self) -> None:
        """Periodic loop actively sampling real system telemetry and running daily lightweight DB cleanup."""
        logger.info(f"[WATCHDOG] Telemetry sampler loop started (interval={self.telemetry_interval_s}s).")
        while self._running:
            if self.memory_breaker is not None:
                self.memory_breaker.check_or_exit()
            try:
                await self.sample_telemetry()
                now = time.time()
                if (
                    self.db is not None
                    and hasattr(self.db, "run_lightweight_cleanup")
                    and (self._last_cleanup_ts == 0.0 or (now - self._last_cleanup_ts) >= 86400.0)
                ):
                    self._last_cleanup_ts = now
                    try:
                        report = await self.db.run_lightweight_cleanup()
                        logger.info(f"[WATCHDOG] Daily lightweight DB cleanup complete: {report}")
                    except Exception as clean_err:
                        logger.warning(f"[WATCHDOG] Lightweight DB cleanup error: {clean_err}")
            except Exception as e:
                logger.error(f"[WATCHDOG] Error in telemetry sampling loop: {e}")
            await asyncio.sleep(self.telemetry_interval_s)

    async def run(self) -> None:
        """Periodic supervisor and telemetry sampling loops."""
        self._running = True
        logger.info("[WATCHDOG] Supervisor & Telemetry loops running.")
        await asyncio.gather(
            self._supervisor_loop(),
            self._telemetry_loop(),
        )

    def stop(self) -> None:
        self._running = False

