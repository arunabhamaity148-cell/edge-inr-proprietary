"""PR8 final brief: S4 purge, S1 skip counters, docs/config consistency, warmup flag."""

from __future__ import annotations

from pathlib import Path

from edge.bus.schemas import FeatureEvent
from edge.config import load_config
from edge.store.db import KillFunnelTracker

ROOT = Path(__file__).resolve().parents[1]
NEW_DOCS = (
    "docs/README.md",
    "docs/ARCHITECTURE.md",
    "docs/STRATEGIES_AND_EDGES.md",
    "docs/VETOS_AND_NEWS.md",
    "docs/RUNBOOK_DEPLOY.md",
    "docs/INDIA_TAX_AND_MATH.md",
)


def test_s4_code_and_yaml_flags_are_gone() -> None:
    assert not (ROOT / "edge/strategies/s4_positioning.py").exists()
    yaml_text = (ROOT / "config/edge.yaml").read_text(encoding="utf-8")
    assert "ab_s4_enabled" not in yaml_text
    assert "ab_s4_symmetric_funding_z" not in yaml_text
    cfg = load_config("config/edge.yaml")
    assert cfg.sniper_v13.ab_basis_eps_v2 is False
    assert cfg.sniper_v13.ab_macro_calendar_enforce is False
    assert cfg.sniper_v13.send_t2_to_telegram is False


def test_s1_skip_counter_records_without_io() -> None:
    funnel = KillFunnelTracker()
    funnel.record("S1-BASIS", "S1_SKIP_COINDCX_STALE_30S")
    funnel.record("S1-BASIS", "S1_SKIP_COOLDOWN_5400S")
    snap = funnel.snapshot()
    stages = {stage for (_day, strat, stage) in snap if strat == "S1-BASIS"}
    assert "S1_SKIP_COINDCX_STALE_30S" in stages
    assert "S1_SKIP_COOLDOWN_5400S" in stages


def test_feature_event_defaults_ready_and_can_mark_warmup() -> None:
    ready = FeatureEvent(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="15m",
        ts=1,
        close=1.0,
        atr_14=0.1,
        rvol_20=1.0,
        rsi_14=50.0,
        ema_50=1.0,
        ema_200=1.0,
        trend_state="CHOP",
        vol_state="VOL_MED",
    )
    warming = FeatureEvent(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="15m",
        ts=1,
        close=1.0,
        atr_14=0.1,
        rvol_20=1.0,
        rsi_14=50.0,
        ema_50=1.0,
        ema_200=1.0,
        trend_state="CHOP",
        vol_state="VOL_MED",
        is_ready=False,
    )
    assert ready.is_ready is True
    assert warming.is_ready is False


def test_new_docs_exist_and_old_docs_are_gone() -> None:
    for rel in NEW_DOCS:
        path = ROOT / rel
        assert path.exists(), rel
        text = path.read_text(encoding="utf-8")
        assert "তুই" in text or "কর" in text or "দেখ" in text
    assert not (ROOT / "docs/RUNBOOK.md").exists()
    assert not (ROOT / "docs/CONFIG.md").exists()
    assert not (ROOT / "docs/audit").exists()
    tax = (ROOT / "docs/INDIA_TAX_AND_MATH.md").read_text(encoding="utf-8")
    assert "UNVERIFIED_LIVE" in tax
    assert "CA" in tax
    deploy = (ROOT / "docs/RUNBOOK_DEPLOY.md").read_text(encoding="utf-8")
    assert "sudo git tag -f pre-pr15" in deploy
    assert "systemctl show -p User" in deploy
    assert "cp " not in deploy
