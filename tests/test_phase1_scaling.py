"""Phase 1: Signal Frequency Scaling Without Alpha Decay — Unit & Regression Suite.

Covers all 5 Phase 1 deliverables:
1. Hybrid Cost-Floored ATR Expected-Move Hurdle (BTC/ETH/Alts, 15m/1h, zero-ATR fallback).
2. Confidence tier recalibration (0.78 / 0.70 / 0.65), 0.50% base risk, and <0.25x combined floor rejection.
3. Directional funding gate, G04 OI collapse split, G14 weekend vs weekday dead zone, RVOL/OI soft scalers,
   and preservation of catastrophic hard gates (News Guard, BTC 4H DD, Spread, Stale Feed, Weekly/Monthly halts).
4. 500ms Binance depth WS URL + SQLite PRAGMAs (cache_size=-16000, journal_size_limit=33554432, mmap_size=0)
   + config (k/v) regression check.
5. Cohort A vs B tagging, msgspec backwards compatibility, non-destructive DB migration, and Kill-Funnel telemetry.
"""

from __future__ import annotations

import math
import sqlite3
import time
from unittest.mock import AsyncMock

import msgspec
import numpy as np
import pytest

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Bar, Candidate, FeatureEvent, Kill, SubScores, VetoDecision, encode
from dataclasses import replace as _dc_replace
from edge.config import EdgeConfig, RiskLimitsConfig, SniperV13Config, load_config
from edge.execution.cost_model import compute_hybrid_atr_hurdle, resolve_tier_floor_pct
from edge.ingest.binance import BinanceFeed
from edge.store.db import Database, get_db_connection
from edge.strategist.main import StrategistService
from edge.veto.gates import GateContext, VetoEngine
from edge.veto.ledger import VetoLedger
from edge.veto.main import VetoService


def _make_candidate(
    *,
    sig_id: str = "P1-TEST-001",
    pair: str = "BTC/USDT:USDT",
    direction: str = "LONG",
    strat: str = "S2-SWEEP",
    entry: float = 50000.0,
    sl: float = 49500.0,
    tp1: float = 50800.0,
    tp2: float = 51600.0,
    conf_raw: float = 0.85,
) -> Candidate:
    return Candidate(
        sig_id=sig_id,
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair=pair,
        dir=direction,
        strat=strat,
        ver="3.1",
        entry_lo=entry,
        entry_hi=entry,
        sl=sl,
        tp=[tp1, tp2, 0.0],
        tp_pct=[0.5, 0.5, 0.0],
        risk_pct=0.005,
        notional_inr=5000.0,
        conf_raw=conf_raw,
        sub_scores=SubScores(0.88, 0.85, 0.85, 0.85, 0.90),
        ttl_s=300,
        max_hold_h=24,
        reason="Phase 1 scaling test",
        is_futures=True,
        ev_net=25.0,
        hurdle=15.0,
    )


# ==============================================================================
# Deliverable 1: Hybrid Cost-Floored ATR Expected-Move Hurdle
# ==============================================================================


def test_hybrid_atr_hurdle_tier_floors_and_timeframes():
    cfg = load_config()
    assert cfg.risk.hurdle_mode == "hybrid_atr"
    assert cfg.risk.k_15m == 1.8
    assert cfg.risk.k_1h == 1.2

    # Tier floors when ATR is small (synced with DEFAULT_TIER_FLOORS_BPS)
    assert math.isclose(resolve_tier_floor_pct("BTC/USDT:USDT", cfg.risk.hurdle_tier_floors_bps), 0.0060)
    assert math.isclose(resolve_tier_floor_pct("ETHUSDT", cfg.risk.hurdle_tier_floors_bps), 0.0060)
    for sym in ("SOL/USDT:USDT", "B-XRP_USDT", "DOGEUSDT"):
        assert math.isclose(resolve_tier_floor_pct(sym, cfg.risk.hurdle_tier_floors_bps), 0.0075)
    for sym in ("LINK/USDT:USDT", "ADAUSDT"):
        assert math.isclose(resolve_tier_floor_pct(sym, cfg.risk.hurdle_tier_floors_bps), 0.0085)
    assert math.isclose(resolve_tier_floor_pct("UNKNOWNUSDT", cfg.risk.hurdle_tier_floors_bps), 0.0100)

    # Low ATR -> floored at tier floor
    assert math.isclose(
        compute_hybrid_atr_hurdle("BTC/USDT:USDT", "15m", atr_val=100.0, entry_price=50000.0, risk_cfg=cfg.risk),
        0.0060,
    )
    # High 15m ATR (0.60% * 1.8 = 1.08% > 0.60%)
    assert math.isclose(
        compute_hybrid_atr_hurdle("BTC/USDT:USDT", "15m", atr_val=300.0, entry_price=50000.0, risk_cfg=cfg.risk),
        0.0108,
        rel_tol=1e-6,
    )
    # 1H multiplier k_1h = 1.2 (1.0% * 1.2 = 1.2% > 0.60% ETH floor)
    assert math.isclose(
        compute_hybrid_atr_hurdle("ETH/USDT:USDT", "1h", atr_val=30.0, entry_price=3000.0, risk_cfg=cfg.risk),
        0.012,
        rel_tol=1e-6,
    )


def test_hybrid_atr_hurdle_zero_and_non_finite_fallbacks():
    cfg = load_config()
    for bad_atr in (None, 0.0, -50.0, float("nan"), float("inf")):
        h = compute_hybrid_atr_hurdle("BTCUSDT", "15m", atr_val=bad_atr, entry_price=50000.0, risk_cfg=cfg.risk)
        assert math.isclose(h, 0.0060)

    assert math.isclose(
        compute_hybrid_atr_hurdle("ETHUSDT", "1h", atr_val=50.0, entry_price=0.0, risk_cfg=cfg.risk),
        0.0060,
    )

    static_cfg = RiskLimitsConfig(hurdle_mode="static", min_expected_move_pct=0.015)
    assert math.isclose(
        compute_hybrid_atr_hurdle("BTCUSDT", "15m", atr_val=100.0, entry_price=50000.0, risk_cfg=static_cfg),
        0.015,
    )


@pytest.mark.asyncio
async def test_strategist_hybrid_atr_unlocks_1pct_btc_15m_setup():
    cfg = load_config()
    bus = AsyncMock()
    svc = StrategistService(bus, cfg)
    now_ms = int(time.time() * 1000)
    norm = "btc_usdt"

    # Realistic 15m BTC ATR = $150 on $50,000 (0.30%) -> hurdle = max(1.8*0.3%, 0.65%) = 0.65%
    feat = FeatureEvent(
        venue="coindcx",
        symbol="BTCUSDT",
        timeframe="15m",
        ts=now_ms,
        close=50000.0,
        atr_14=150.0,
        rvol_20=1.6,
        rsi_14=55.0,
        ema_50=49800.0,
        ema_200=49200.0,
        trend_state="TREND_UP",
        vol_state="VOL_MED",
    )
    svc._latest_features[("coindcx", norm, "15m")] = (time.time(), feat)
    svc._latest_price[f"coindcx:{norm}"] = 50000.0
    svc._latest_price[f"binance:{norm}"] = 50000.0
    svc._latest_price["usdt_inr"] = 90.0
    svc._latest_funding[norm] = 0.0001

    # Risk dist = 450 (0.90%), TP1 = 50000 + 1.5*450 = 50675 (1.35% move < 1.5% legacy, > 0.65% hybrid)
    raw_cand = _make_candidate(
        sig_id="S2-HYBRID-UNLOCK",
        pair="BTC/USDT:USDT",
        strat="S2-SWEEP",
        entry=50000.0,
        sl=49550.0,
        tp1=50675.0,
        tp2=51350.0,
        conf_raw=0.92,
    )
    bar = Bar(
        venue="coindcx",
        symbol="BTCUSDT",
        timeframe="15m",
        open_ts=now_ms - 900_000,
        close_ts=now_ms,
        open=49900.0,
        high=50100.0,
        low=49700.0,
        close=50000.0,
        volume=100.0,
        is_closed=True,
        stale=False,
    )
    tail_15m = np.zeros((25, 6), dtype=np.float64)
    for i in range(25):
        tail_15m[i] = [now_ms - (25 - i) * 900_000, 49900.0, 50100.0, 49800.0, 50000.0, 50.0]
    tail_15m[-2] = [now_ms - 1_800_000, 49900.0, 50050.0, 49680.0, 49950.0, 140.0]
    tail_15m[-1] = [now_ms - 900_000, 49950.0, 50100.0, 49900.0, 50000.0, 90.0]
    tail_1h = np.zeros((30, 6), dtype=np.float64)
    for i in range(30):
        tail_1h[i] = [now_ms - (30 - i) * 3_600_000, 49800.0, 50200.0, 49600.0, 50000.0, 200.0]

    await svc._process_and_publish_candidate(raw_cand, bar, norm, tail_15m, tail_1h)
    assert bus.publish.called
    emitted = bus.publish.call_args[0][1]
    assert 0.0 < emitted.risk_pct <= 0.0075  # 0.50% base risk with bounded edge boost (< 1% old base)


# ==============================================================================
# Deliverable 2 & 3: Confidence Tiers, Combined Floor, Refactored & Hard Gates
# ==============================================================================


def test_confidence_tiers_and_combined_multiplier_floor():
    cfg = load_config()
    assert cfg.risk.default_risk_pct == 0.005
    assert cfg.veto.min_confidence_fire == 0.78
    assert cfg.veto.min_confidence_half_size == 0.70
    assert cfg.veto.min_confidence_watchlist == 0.65

    engine = VetoEngine(_dc_replace(cfg, sniper_v13=SniperV13Config(enabled=False)))
    ctx = GateContext.create_valid()

    # T1 (>= 0.78) -> 1.00x
    d_t1 = engine.evaluate(_make_candidate(conf_raw=0.78), ctx)
    assert d_t1.passed is True
    assert d_t1.action == "FIRE_T1"
    assert d_t1.size_multiplier == 1.00

    # T2 (0.70 <= score < 0.78) -> 0.65x
    d_t2 = engine.evaluate(_make_candidate(conf_raw=0.72), ctx)
    assert d_t2.passed is True
    assert d_t2.action == "FIRE_T2"
    assert d_t2.size_multiplier == 0.65

    # Watchlist (0.65 <= score < 0.70) -> telemetry only, passed=False
    d_wl = engine.evaluate(_make_candidate(conf_raw=0.67), ctx)
    assert d_wl.passed is False
    assert d_wl.action == "WATCHLIST"
    assert d_wl.size_multiplier == 0.0

    # Reject (< 0.65)
    d_low = engine.evaluate(_make_candidate(conf_raw=0.64), ctx)
    assert d_low.passed is False
    assert d_low.action == "VETO"

    # Combined multiplier floor (< 0.25x rejected):
    # T2 (0.65) * funding soft (0.60) * G14 soft (0.65) * RVOL soft (0.75) = 0.190 < 0.25 -> REJECT
    ctx_stack = GateContext.create_valid(
        funding_z=2.3,
        is_dead_zone=True,
        rvol_pctl=0.97,
    )
    d_floor = engine.evaluate(_make_candidate(conf_raw=0.74, direction="LONG", strat="S2-SWEEP"), ctx_stack)
    assert d_floor.passed is False
    assert d_floor.action == "VETO"
    assert d_floor.size_multiplier == 0.0
    assert any("SOFT_DEGRADER_FLOOR" in r for r in d_floor.veto_reasons)


def test_directional_funding_gate():
    engine = VetoEngine(load_config())

    # Crowded longs (funding_z = +3.2):
    # LONG (with crowded side, |z| > 3.0) -> HARD VETO
    d_long_hard = engine.evaluate(
        _make_candidate(direction="LONG", conf_raw=0.90),
        GateContext.create_valid(funding_z=3.2),
    )
    assert d_long_hard.passed is False
    assert d_long_hard.penalties["G01_FUNDING_CROWDED_EXTREME"] == 1.0

    # LONG (with crowded side, 2.0 < |z| <= 3.0) -> SOFT 0.60x
    d_long_soft = engine.evaluate(
        _make_candidate(direction="LONG", conf_raw=0.90),
        GateContext.create_valid(funding_z=2.5),
    )
    assert d_long_soft.passed is True
    assert d_long_soft.size_multiplier == 0.60

    # SHORT (contrarian against crowded longs, even at +3.5z) -> 1.0x PASS
    d_short_contra = engine.evaluate(
        _make_candidate(direction="SHORT", strat="S1-BASIS", sl=50500.0, tp1=49200.0, tp2=48400.0, conf_raw=0.90),
        GateContext.create_valid(funding_z=3.5),
    )
    assert d_short_contra.passed is True
    assert d_short_contra.size_multiplier == 1.00


def test_g04_oi_collapse_split_and_g14_dead_zone_and_rvol_scalers():
    engine = VetoEngine(load_config())

    # G04 catastrophic flush (15m drop > 12% or 1h drop > 20%) -> HARD VETO even for S2
    d_flush_15m = engine.evaluate(
        _make_candidate(strat="S2-SWEEP", conf_raw=0.90),
        GateContext.create_valid(oi_delta_15m_pct=-0.13),
    )
    assert d_flush_15m.passed is False
    assert d_flush_15m.penalties["G04_OI_COLLAPSE"] == 1.0

    d_flush_1h = engine.evaluate(
        _make_candidate(strat="S2-SWEEP", conf_raw=0.90),
        GateContext.create_valid(oi_delta_1h_pct=-0.21),
    )
    assert d_flush_1h.passed is False
    assert d_flush_1h.penalties["G04_OI_COLLAPSE"] == 1.0

    # G04 moderate drop (4% - 12%): S2 passes 1.0x, S4 gets 0.75x, S1/S3 get 0.50x
    ctx_mod_oi = GateContext.create_valid(oi_delta_15m_pct=-0.08)
    assert engine.evaluate(_make_candidate(strat="S2-SWEEP", conf_raw=0.90), ctx_mod_oi).size_multiplier == 1.0
    assert engine.evaluate(_make_candidate(strat="S4-POSN", conf_raw=0.90), ctx_mod_oi).size_multiplier == 0.75
    assert engine.evaluate(_make_candidate(strat="S1-BASIS", conf_raw=0.90), ctx_mod_oi).size_multiplier == 0.50
    assert engine.evaluate(_make_candidate(strat="S3-COIL", conf_raw=0.90), ctx_mod_oi).size_multiplier == 0.50

    # G14 Dead Zone: S3 weekend UTC -> HARD VETO; S1/S2 weekday dead zone -> SOFT 0.65x
    d_s3_wknd = engine.evaluate(
        _make_candidate(strat="S3-COIL", conf_raw=0.90),
        GateContext.create_valid(is_weekend_utc=True),
    )
    assert d_s3_wknd.passed is False
    assert d_s3_wknd.penalties["G14_DEAD_ZONE"] == 1.0

    d_s2_asian = engine.evaluate(
        _make_candidate(strat="S2-SWEEP", conf_raw=0.90),
        GateContext.create_valid(is_dead_zone=True, is_weekend_utc=False),
    )
    assert d_s2_asian.passed is True
    assert d_s2_asian.size_multiplier == 0.65

    # RVOL > 0.95 & OI spike 3.0 < z <= 4.5 -> SOFT 0.75x for S2/S3; HARD VETO only > 4.5z
    d_rvol = engine.evaluate(
        _make_candidate(strat="S3-COIL", conf_raw=0.90),
        GateContext.create_valid(rvol_pctl=0.97, oi_delta_15m_z=3.4),
    )
    assert d_rvol.passed is True
    assert d_rvol.size_multiplier == 0.75

    d_oi_extreme = engine.evaluate(
        _make_candidate(strat="S3-COIL", conf_raw=0.90),
        GateContext.create_valid(oi_delta_15m_z=4.6),
    )
    assert d_oi_extreme.passed is False
    assert d_oi_extreme.penalties["G05_OI_SPIKE_EXTREME"] == 1.0


def test_catastrophic_gates_remain_hard():
    engine = VetoEngine(load_config())
    cand = _make_candidate(conf_raw=0.95)

    assert engine.evaluate(cand, GateContext.create_valid(btc_4h_drawdown=0.11)).passed is False
    assert engine.evaluate(cand, GateContext.create_valid(spread_bps=36.0)).passed is False
    assert engine.evaluate(cand, GateContext.create_valid(feed_age_s=65.0)).passed is False
    assert engine.evaluate(cand, GateContext.create_valid(loss_limit_breached=True)).passed is False
    assert (
        engine.evaluate(
            cand,
            GateContext.create_valid(is_macro_blackout=True, has_structural_adverse_news=True),
        ).passed
        is False
    )


# ==============================================================================
# Deliverable 4 & 5: Memory Guardrails, SQLite PRAGMAs, Cohort A/B, Kill-Funnel
# ==============================================================================


def test_binance_public_stream_uses_500ms_depth():
    feed = BinanceFeed(symbols=["BTC/USDT:USDT", "ETH/USDT:USDT"])
    url = feed.build_public_stream_url()
    assert "depth20@500ms" in url
    assert "depth20@100ms" not in url


@pytest.mark.asyncio
async def test_sqlite_pragmas_and_kv_config_regression(tmp_path):
    db_file = tmp_path / "phase1_pragmas.db"
    db = Database(db_file)
    await db.init_db()

    async with get_db_connection(db_file) as conn:
        r_cache = await (await conn.execute("PRAGMA cache_size;")).fetchone()
        r_jlim = await (await conn.execute("PRAGMA journal_size_limit;")).fetchone()
        r_mmap = await (await conn.execute("PRAGMA mmap_size;")).fetchone()
        r_jmode = await (await conn.execute("PRAGMA journal_mode;")).fetchone()
        assert r_cache is not None and r_jlim is not None and r_mmap is not None and r_jmode is not None
        cache_sz, j_lim, mmap_sz, j_mode = r_cache[0], r_jlim[0], r_mmap[0], r_jmode[0]
        from edge.config import load_config
        from edge.store.sqlite_util import sqlite_cache_size

        assert int(cache_sz) == int(load_config().db.cache_size) == sqlite_cache_size() == -8000
        assert int(j_lim) == 33554432
        assert int(mmap_sz) == 0
        assert str(j_mode).lower() == "wal"

    # Regression check: config table strictly uses k/v columns
    await db.set_config("killswitch", "1")
    assert await db.get_config("killswitch") == "1"

    cfg = load_config()
    cfg_db = EdgeConfig(
        env=cfg.env,
        risk=cfg.risk,
        veto=cfg.veto,
        db=type(cfg.db)(path=str(db_file)),
    )
    bus = AsyncNatsBus(env="test")
    await bus.connect()
    strat_svc = StrategistService(bus, cfg_db)
    await strat_svc.on_risk_override_msg(b'{"multiplier": 1.25}')
    assert await db.get_config("size_override") == "1.25"
    await strat_svc.on_killswitch_msg(encode(Kill(state=True, reason="test", actor="human", ts=1700000000000)))
    assert await db.get_config("killswitch") == "1"


def test_cohort_ab_tagging_and_msgspec_backwards_compat():
    engine = VetoEngine(load_config())

    # Cohort A: conf >= 0.85, expected move >= 1.5%, no demoted gate triggered
    cand_a = _make_candidate(entry=50000.0, sl=49200.0, tp1=50900.0, conf_raw=0.88)  # 1.8% move
    dec_a = engine.evaluate(cand_a, GateContext.create_valid())
    assert dec_a.passed is True
    assert dec_a.cohort == "A"

    # Cohort B via lower confidence (0.74 < 0.85)
    cand_b_conf = _make_candidate(entry=50000.0, sl=49200.0, tp1=50900.0, conf_raw=0.74)
    assert engine.evaluate(cand_b_conf, GateContext.create_valid()).cohort == "B"

    # Cohort B via sub-1.5% move (0.90% < 1.5%)
    cand_b_move = _make_candidate(entry=50000.0, sl=49700.0, tp1=50450.0, conf_raw=0.90)
    assert engine.evaluate(cand_b_move, GateContext.create_valid()).cohort == "B"

    # Cohort B via demoted gate (dead zone or rvol >= 0.95)
    assert engine.evaluate(cand_a, GateContext.create_valid(is_dead_zone=True)).cohort == "B"
    assert engine.evaluate(cand_a, GateContext.create_valid(rvol_pctl=0.96)).cohort == "B"

    # msgspec backwards compatibility: legacy VetoDecision JSON without `cohort` decodes cleanly
    encoded = msgspec.json.encode(dec_a)
    legacy_payload = encoded.replace(b',"cohort":"A"', b"").replace(b'"cohort":"A",', b"")
    decoded = msgspec.json.decode(legacy_payload, type=VetoDecision)
    assert decoded.cohort == ""


@pytest.mark.asyncio
async def test_kill_funnel_flush_and_legacy_db_migration(tmp_path):
    # Create a legacy DB missing signals.cohort, veto_log.cohort, and kill_funnel table
    db_file = tmp_path / "legacy_edge.db"
    with sqlite3.connect(db_file) as conn:
        conn.executescript(
            """
            CREATE TABLE config (k TEXT PRIMARY KEY, v TEXT NOT NULL, updated_at INTEGER);
            CREATE TABLE metrics (ts INTEGER PRIMARY KEY, rss_kb INTEGER, lag_ms INTEGER, feed_state TEXT, n_cand INTEGER, n_fired INTEGER, conf_hist TEXT);
            CREATE TABLE signals (sig_id TEXT PRIMARY KEY, ts_utc INTEGER NOT NULL, venue TEXT NOT NULL, pair TEXT NOT NULL, dir TEXT NOT NULL, strat_id TEXT NOT NULL, entry_lo REAL NOT NULL, entry_hi REAL NOT NULL, sl REAL NOT NULL, approved_risk_pct REAL, state TEXT, created_at INTEGER);
            CREATE TABLE veto_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, rule_id TEXT NOT NULL, severity TEXT NOT NULL, detail TEXT NOT NULL, blocked_sig TEXT NOT NULL, conf_final REAL, veto_hash TEXT);
            """
        )
        conn.commit()

    db = Database(db_file)
    await db.init_db()

    # Verify non-destructive migrations added cohort and kill_funnel
    async with get_db_connection(db_file) as conn:
        sig_cols = {r[1] for r in await (await conn.execute("PRAGMA table_info(signals);")).fetchall()}
        veto_cols = {r[1] for r in await (await conn.execute("PRAGMA table_info(veto_log);")).fetchall()}
        tables = {r[0] for r in await (await conn.execute("SELECT name FROM sqlite_master WHERE type='table';")).fetchall()}
        assert "cohort" in sig_cols
        assert "cohort" in veto_cols
        assert "kill_funnel" in tables

    # Verify VetoService kill_funnel tracking + flush + VetoLedger cohort persistence
    cfg = load_config()
    bus = AsyncNatsBus(env="test")
    await bus.connect()
    engine = VetoEngine(cfg)
    ledger = VetoLedger(db_file)
    svc = VetoService(engine, ledger, bus)

    now = time.time()
    norm = "btc_usdt"
    svc._last_tick_ts[norm] = now
    svc._latest_price[norm] = 50000.0
    svc._latest_funding_ann[norm] = 0.02
    svc._latest_basis_bps[norm] = 1.0
    svc._latest_spread_bps[norm] = 3.0
    svc._latest_depth_notional[norm] = 500000.0
    svc._latest_depth_mult[norm] = 500000.0

    cand = _make_candidate(sig_id="KF-TEST-1", conf_raw=0.80, tp1=50800.0)
    await svc.on_candidate_msg(encode(cand))
    flushed = await svc.flush_kill_funnel()
    assert flushed >= 2

    rows = await db.get_kill_funnel()
    stages = {r["gate_or_stage"]: r["count"] for r in rows}
    assert stages.get("CANDIDATE_RECEIVED") == 1
    # conf 0.80 is below sniper fire_t1_min_score 85, so the live path records FIRE_T2.
    # send_t2_to_telegram is false, so delivery is suppressed after the veto pass.
    assert stages.get("FIRE_T2") == 1
    assert stages.get("T2_SUPPRESSED_NO_BUDGET") == 1

    # Verify VetoLedger persisted cohort
    recent = await ledger.aget_recent_vetoes(limit=5)
    assert len(recent) >= 1
    assert recent[0]["cohort"] in ("A", "B")
