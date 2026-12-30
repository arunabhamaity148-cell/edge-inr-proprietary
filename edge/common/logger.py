"""EDGE/INR Structured Logging and Memory Monitoring Subsystem.

Blueprint §1.4:
- structlog-style JSON formatting.
- RSS memory sampler & circuit breaker (<85% of MemoryMax).
- Cross-platform support (Linux ru_maxrss / Windows psutil).
"""

# Optional structlog integration with standard logging fallback
import importlib.util
import json
import logging
import os
import sys
import threading
import time
import weakref
from collections.abc import Callable
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

HAVE_STRUCTLOG = importlib.util.find_spec("structlog") is not None

_EXIT_HOOKS: list[Any] = []
_EXIT_HOOKS_LOCK = threading.Lock()


def register_exit_hook(hook: Callable[[], Any]) -> None:
    """Register a cleanup callback invoked before MemoryBreaker terminates the process."""
    with _EXIT_HOOKS_LOCK:
        ref: Any = weakref.WeakMethod(hook) if getattr(hook, "__self__", None) is not None else hook
        for existing in _EXIT_HOOKS:
            resolved = existing() if isinstance(existing, weakref.WeakMethod) else existing
            if resolved == hook:
                return
        _EXIT_HOOKS.append(ref)


def unregister_exit_hook(hook: Callable[[], Any]) -> None:
    """Remove a previously registered MemoryBreaker exit hook."""
    with _EXIT_HOOKS_LOCK:
        kept: list[Any] = []
        for existing in _EXIT_HOOKS:
            resolved = existing() if isinstance(existing, weakref.WeakMethod) else existing
            if resolved is not None and resolved != hook:
                kept.append(existing)
        _EXIT_HOOKS[:] = kept


def _run_exit_hooks() -> None:
    """Execute registered cleanup hooks cleanly before MemoryBreaker exits."""
    with _EXIT_HOOKS_LOCK:
        alive_refs: list[Any] = []
        callbacks: list[Callable[[], Any]] = []
        for existing in _EXIT_HOOKS:
            resolved = existing() if isinstance(existing, weakref.WeakMethod) else existing
            if resolved is not None:
                alive_refs.append(existing)
                callbacks.append(resolved)
        _EXIT_HOOKS[:] = alive_refs

    for cb in callbacks:
        try:
            cb()
        except Exception as exc:
            logging.error(f"[OOM_BREAKER] Exit cleanup hook failed: {exc}")


def get_rss_kb() -> int:
    """Return current process Resident Set Size in Kilobytes across platforms.

    On Linux, ru_maxrss only reports peak (high-water mark) RSS. We read current VmRSS
    from /proc/self/status first, falling back to psutil, then resource.getrusage (P1-07).
    """
    # 1. Linux /proc/self/status for accurate current VmRSS
    try:
        with open("/proc/self/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return int(parts[1])
    except Exception as exc:
        _ = exc

    # 2. Windows / cross-platform current RSS via psutil
    try:
        import psutil
        return int(psutil.Process(os.getpid()).memory_info().rss / 1024)
    except Exception as exc:
        _ = exc

    # 3. Fallback to resource (macOS / BSD)
    try:
        import resource
        rusage = resource.getrusage(resource.RUSAGE_SELF)
        if sys.platform == "darwin":
            return int(rusage.ru_maxrss / 1024)
        return int(rusage.ru_maxrss)
    except Exception as exc:
        _ = exc
        return 0


class JsonFormatter(logging.Formatter):
    """Zero-dependency JSON log formatter for structured audit trails."""

    def format(self, record: logging.LogRecord) -> str:
        log_entry: dict[str, Any] = {
            "ts": int(record.created * 1000),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "proc_id": os.getpid(),
            "rss_kb": get_rss_kb(),
        }
        if record.exc_info:
            log_entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(log_entry)


def setup_logger(
    name: str = "edge",
    level: str = "INFO",
    log_dir: str | Path | None = None,
    max_mb: int = 10,
    backup_count: int = 5,
) -> logging.Logger:
    """Configure structured rotating logger with JSON output."""
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.handlers.clear()

    # Console Handler (JSON stdout)
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(JsonFormatter())
    logger.addHandler(console_handler)

    # Optional Rotating File Handler (10MB x 5 per Blueprint §1.4)
    if log_dir is not None:
        p = Path(log_dir)
        p.mkdir(parents=True, exist_ok=True)
        log_file = p / f"{name}.log"
        file_handler = RotatingFileHandler(
            log_file,
            maxBytes=max_mb * 1024 * 1024,
            backupCount=backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(JsonFormatter())
        logger.addHandler(file_handler)

    logger.propagate = False
    return logger


class MemoryBreaker:
    """RSS Circuit Breaker enforcing Blueprint §1.4.

    Samples RSS every check; if RSS > memory_kill_ratio * memory_max_mb,
    terminates the process cleanly with exit code 42 to trigger a systemd restart
    even when invoked from inside a child asyncio.Task.
    """

    def __init__(
        self,
        memory_max_mb: int = 320,
        kill_ratio: float = 0.85,
        proc_name: str = "process",
        hard_exit: bool | None = None,
        on_exit: Callable[[], Any] | None = None,
    ):
        self.max_kb = memory_max_mb * 1024
        self.kill_threshold_kb = int(self.max_kb * kill_ratio)
        self.proc_name = proc_name
        self._last_check_ts: float = 0.0
        self._on_exit = on_exit
        if hard_exit is None:
            self._hard_exit = (
                os.getenv("EDGE_ENV", "").strip().lower() != "test"
                and "pytest" not in sys.modules
            )
        else:
            self._hard_exit = bool(hard_exit)

    def check(self, now_ts: float | None = None) -> bool:
        """Sample RSS; if threshold breached, return False (or trigger exit)."""
        now = now_ts or time.time()
        # Enforce 5-second sampling cadence
        if now - self._last_check_ts < 5.0:
            return True

        self._last_check_ts = now
        current_kb = get_rss_kb()
        if current_kb > self.kill_threshold_kb:
            logging.critical(
                f"[OOM_BREAKER] {self.proc_name} RSS {current_kb} KB exceeded "
                f"kill threshold {self.kill_threshold_kb} KB (>85% of {self.max_kb} KB). Halting with exit(42)."
            )
            return False
        return True

    def check_or_exit(self, now_ts: float | None = None) -> None:
        """Sample RSS; if threshold breached, flush writers/logs and exit with 42 (P1-47)."""
        if not self.check(now_ts):
            if self._on_exit is not None:
                try:
                    self._on_exit()
                except Exception as exc:
                    logging.error(f"[OOM_BREAKER] on_exit hook failed: {exc}")
            _run_exit_hooks()
            try:
                sys.stdout.flush()
                sys.stderr.flush()
                logging.shutdown()
            except Exception as exc:
                _ = exc
            if self._hard_exit:
                os._exit(42)
            else:
                sys.exit(42)


_CGROUP_UNLIMITED_BYTES = 1 << 60


def read_cgroup_memory_max_mb(
    cgroup_root: str = "/sys/fs/cgroup",
    proc_cgroup_path: str = "/proc/self/cgroup",
) -> int | None:
    """Return this process cgroup memory cap in MB, or None when unlimited/unavailable."""
    rel = ""
    try:
        with open(proc_cgroup_path, encoding="utf-8") as fh:
            for line in fh:
                parts = line.strip().split(":")
                if len(parts) == 3 and parts[0] == "0":
                    rel = parts[2].lstrip("/")
                    break
                if len(parts) == 3 and "memory" in parts[1].split(","):
                    rel = parts[2].lstrip("/")
    except OSError:
        rel = ""

    candidates = [
        Path(cgroup_root) / rel / "memory.max" if rel else Path(cgroup_root) / "memory.max",
        Path(cgroup_root) / "memory.max",
        Path(cgroup_root) / "memory" / rel / "memory.limit_in_bytes" if rel else Path(cgroup_root) / "memory" / "memory.limit_in_bytes",
        Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
    ]
    for path in candidates:
        try:
            raw = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if not raw or raw == "max":
            continue
        try:
            value = int(raw)
        except ValueError:
            continue
        if value <= 0 or value >= _CGROUP_UNLIMITED_BYTES:
            continue
        return max(1, value // (1024 * 1024))
    return None


def resolve_memory_limit(
    config_max_mb: int | None = None,
    default_max_mb: int = 320,
    env_var: str | None = None,
    cgroup_max_mb: int | None = None,
    read_cgroup: bool = True,
) -> tuple[int, str]:
    """Resolve MemoryBreaker limit.

    Precedence: cgroup memory.max, service env, EDGE_MEMORY_MAX_MB, config, default.
    """
    if cgroup_max_mb is None and read_cgroup:
        cgroup_max_mb = read_cgroup_memory_max_mb()
    if cgroup_max_mb is not None and int(cgroup_max_mb) > 0:
        return int(cgroup_max_mb), "cgroup"

    for var_name in (env_var, "EDGE_MEMORY_MAX_MB"):
        if not var_name:
            continue
        raw = os.getenv(var_name, "").strip()
        if raw:
            try:
                parsed = int(raw)
                if parsed > 0:
                    return parsed, var_name
            except ValueError as exc:
                logging.warning(f"[OOM_BREAKER] Ignoring invalid {var_name}='{raw}': {exc}")
    if config_max_mb is not None and int(config_max_mb) > 0:
        return int(config_max_mb), "config"
    return int(default_max_mb), "default"


def resolve_memory_max_mb(
    config_max_mb: int | None = None,
    default_max_mb: int = 320,
    env_var: str | None = None,
    cgroup_max_mb: int | None = None,
    read_cgroup: bool = True,
) -> int:
    """Resolve MemoryBreaker limit (MB). See resolve_memory_limit for precedence."""
    limit_mb, _source = resolve_memory_limit(
        config_max_mb=config_max_mb,
        default_max_mb=default_max_mb,
        env_var=env_var,
        cgroup_max_mb=cgroup_max_mb,
        read_cgroup=read_cgroup,
    )
    return limit_mb


_RL_STATE: dict[str, list[float]] = {}  # key -> [last_emit_ts, suppressed_count]


def log_decode_error(log, msg: str, interval_s: float = 60.0) -> None:
    """Rate-limited WARNING for message-decode/handler failures (was debug-level and invisible in prod).

    Emits at most one WARNING per `interval_s` per message prefix and reports how many were suppressed.
    """
    import time as _t

    key = msg.split(":", 1)[0][:80]
    now = _t.monotonic()
    st = _RL_STATE.get(key)
    if st is None:
        _RL_STATE[key] = [now, 0.0]
        log.warning(msg)
        return
    if now - st[0] >= interval_s:
        n = int(st[1])
        st[0], st[1] = now, 0.0
        log.warning(f"{msg} (+{n} similar suppressed in last {interval_s:.0f}s)" if n else msg)
    else:
        st[1] += 1.0
