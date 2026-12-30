"""MemoryBreaker limit resolution and VPS-B baseline headroom."""

from __future__ import annotations

from pathlib import Path

import pytest

from edge.common.logger import MemoryBreaker, read_cgroup_memory_max_mb, resolve_memory_limit, resolve_memory_max_mb

BASELINE_RSS_KB = 190 * 1024


def test_cgroup_limit_beats_env_config_and_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDGE_TRACKER_MEMORY_MAX_MB", "512")
    monkeypatch.setenv("EDGE_MEMORY_MAX_MB", "400")
    limit, source = resolve_memory_limit(
        config_max_mb=350,
        default_max_mb=320,
        env_var="EDGE_TRACKER_MEMORY_MAX_MB",
        cgroup_max_mb=320,
        read_cgroup=False,
    )
    assert (limit, source) == (320, "cgroup")


def test_env_config_default_precedence_without_cgroup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EDGE_TG_MEMORY_MAX_MB", raising=False)
    monkeypatch.delenv("EDGE_MEMORY_MAX_MB", raising=False)
    monkeypatch.setenv("EDGE_TG_MEMORY_MAX_MB", "300")
    assert resolve_memory_limit(None, 280, "EDGE_TG_MEMORY_MAX_MB", read_cgroup=False) == (300, "EDGE_TG_MEMORY_MAX_MB")

    monkeypatch.delenv("EDGE_TG_MEMORY_MAX_MB", raising=False)
    monkeypatch.setenv("EDGE_MEMORY_MAX_MB", "290")
    assert resolve_memory_limit(None, 280, "EDGE_TG_MEMORY_MAX_MB", read_cgroup=False) == (290, "EDGE_MEMORY_MAX_MB")

    monkeypatch.delenv("EDGE_MEMORY_MAX_MB", raising=False)
    assert resolve_memory_limit(320, 280, "EDGE_TG_MEMORY_MAX_MB", read_cgroup=False) == (320, "config")
    assert resolve_memory_limit(None, 280, "EDGE_TG_MEMORY_MAX_MB", read_cgroup=False) == (280, "default")


def test_read_cgroup_memory_max_mb_parses_v2_and_ignores_unlimited(tmp_path: Path) -> None:
    proc = tmp_path / "cgroup"
    proc.write_text("0::/system.slice/edge-tg.service\n", encoding="utf-8")
    unit = tmp_path / "sys" / "system.slice" / "edge-tg.service"
    unit.mkdir(parents=True)
    (unit / "memory.max").write_text("max\n", encoding="utf-8")
    assert read_cgroup_memory_max_mb(str(tmp_path / "sys"), str(proc)) is None

    (unit / "memory.max").write_text(str(280 * 1024 * 1024) + "\n", encoding="utf-8")
    assert read_cgroup_memory_max_mb(str(tmp_path / "sys"), str(proc)) == 280


def test_breaker_threshold_stays_above_measured_baseline() -> None:
    tracker = MemoryBreaker(memory_max_mb=320, kill_ratio=0.74, hard_exit=False)
    telegram = MemoryBreaker(memory_max_mb=280, kill_ratio=0.78, hard_exit=False)
    assert tracker.kill_threshold_kb > BASELINE_RSS_KB
    assert telegram.kill_threshold_kb > BASELINE_RSS_KB
    assert tracker.kill_threshold_kb < tracker.max_kb
    assert telegram.kill_threshold_kb < telegram.max_kb


def test_pr4_caps_trip_on_measured_baseline() -> None:
    tracker = MemoryBreaker(memory_max_mb=220, kill_ratio=0.74, hard_exit=False)
    telegram = MemoryBreaker(memory_max_mb=210, kill_ratio=0.78, hard_exit=False)
    assert tracker.kill_threshold_kb == 166707
    assert telegram.kill_threshold_kb == 167731
    assert tracker.kill_threshold_kb < BASELINE_RSS_KB
    assert telegram.kill_threshold_kb < BASELINE_RSS_KB


def test_breaker_recovers_after_restart_when_rss_is_baseline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("edge.common.logger.get_rss_kb", lambda: BASELINE_RSS_KB)
    breaker = MemoryBreaker(memory_max_mb=320, kill_ratio=0.74, proc_name="A8:tracker", hard_exit=False)
    breaker.check_or_exit(now_ts=1_700_000_000.0)
    restarted = MemoryBreaker(memory_max_mb=280, kill_ratio=0.78, proc_name="P8:tg.bridge", hard_exit=False)
    restarted.check_or_exit(now_ts=1_700_000_010.0)


def test_tg_and_tracker_use_shared_resolver() -> None:
    tg = Path("edge/tg/main.py").read_text(encoding="utf-8")
    tracker = Path("edge/tracker/main.py").read_text(encoding="utf-8")
    assert "resolve_memory_limit" in tg
    assert "EDGE_TG_MEMORY_MAX_MB" in tg
    assert "resolve_memory_limit" in tracker
    assert "EDGE_TRACKER_MEMORY_MAX_MB" in tracker
    assert resolve_memory_max_mb(None, 280, "EDGE_TG_MEMORY_MAX_MB", cgroup_max_mb=280, read_cgroup=False) == 280
