"""Macro calendar (DST + 4 phases + enforce flag) and basis-eps flag."""
import dataclasses
import time
from datetime import datetime, timezone

import numpy as np

from edge.bus.schemas import Candidate, SubScores
from edge.config import load_config
from edge.news.macro_calendar import (
    BLACKOUT, DECAY, IMPULSE, NONE, PRE_DRIFT, MacroCalendar, _us_eastern_offset_hours, local_to_utc_ts,
)
from edge.veto.gates import GateContext, VetoEngine

T = 1_800_000_000.0  # arbitrary release time


def _utc(local: str) -> datetime:
    return datetime.fromtimestamp(local_to_utc_ts(local), tz=timezone.utc)


def test_dst_conversion_est_vs_edt():
    assert _utc("2027-03-10 08:30").strftime("%H:%M") == "13:30"  # EST (DST starts Mar 14 2027)
    assert _utc("2027-03-17 14:00").strftime("%H:%M") == "18:00"  # EDT
    assert _utc("2027-11-05 08:30").strftime("%H:%M") == "12:30"  # EDT (DST ends Nov 7 2027)
    assert _utc("2027-11-10 08:30").strftime("%H:%M") == "13:30"  # EST


def test_fallback_offset_rule_matches_zoneinfo():
    for local, off in (("2027-03-10 08:30", -5), ("2027-03-17 14:00", -4), ("2027-11-05 08:30", -4), ("2027-11-10 08:30", -5)):
        assert _us_eastern_offset_hours(_utc(local)) == off


def _cal(tier="A"):
    return MacroCalendar([(T, "CPI", tier)])


def _st(cal, close_off_min, bar_min=15):
    close = T + close_off_min * 60.0
    return cal.state_for_bar(close - bar_min * 60.0, close)


def test_four_phase_windows_tier_a():
    c = _cal("A")
    assert _st(c, -130).phase == NONE
    pre = _st(c, -60)
    assert pre.phase == PRE_DRIFT and pre.size_mult == 0.70 and pre.block_breakout and not pre.block_mr
    assert _st(c, -10).phase == BLACKOUT
    b = _st(c, 15)  # the 15m bar that CONTAINS the release closes at T+15
    assert b.phase == BLACKOUT and b.size_mult == 0.0 and b.block_mr and b.block_breakout
    imp = _st(c, 30)
    assert imp.phase == IMPULSE and imp.size_mult == 0.75
    dec = _st(c, 60)
    assert dec.phase == DECAY and 0.75 < dec.size_mult < 1.0
    assert abs(dec.size_mult - (1 - 0.25 * 2 ** (-0.5))) < 1e-9
    assert _st(c, 200).phase == NONE


def test_tier_b_is_milder():
    c = _cal("B")
    pre = _st(c, -60)
    assert pre.phase == PRE_DRIFT and pre.size_mult == 0.85 and not pre.block_breakout
    assert _st(c, -10).phase != BLACKOUT  # Tier B blackout only [-5m, +5m] / bar overlap
    assert _st(c, 15).phase == BLACKOUT


def test_calendar_is_fail_soft(tmp_path):
    assert len(MacroCalendar.load(str(tmp_path / "missing.yaml"))) == 0
    bad = tmp_path / "bad.yaml"
    bad.write_text("events:\n  - {name: X, tier: A, local: 'not-a-date'}\n  - {name: Y, tier: A, local: '2027-01-13 08:30'}\n")
    assert len(MacroCalendar.load(str(bad))) == 1
    assert MacroCalendar([]).state_for_bar(float("nan"), 1.0).phase == NONE


def test_real_yaml_loads_and_is_dst_correct():
    cal = MacroCalendar.load()
    assert len(cal) >= 50
    assert cal._ts == sorted(cal._ts)
    for ts, (name, _tier) in zip(cal._ts, cal._meta, strict=True):
        h = datetime.fromtimestamp(ts, tz=timezone.utc).hour
        assert (h in (18, 19)) if name == "FOMC" else (h in (12, 13))


def _cand(strat="S5-VWAP", tag=""):
    return Candidate(
        sig_id=f"M-{strat}-{time.time_ns()}{tag}", ts=int(time.time() * 1000), venue="coindcx", pair="SOLUSDT", dir="SHORT",
        strat=strat, ver="3.0", entry_lo=99.95, entry_hi=100.05, sl=101.6, tp=[98.08, 96.8, 0.0], tp_pct=[1.0, 0.0, 0.0],
        risk_pct=0.005, notional_inr=5000.0, conf_raw=0.90,
        sub_scores=SubScores(setup=0.90, align=0.88, regime=0.86, rail=0.88, news=0.95), ttl_s=300, max_hold_h=12,
        reason="t", is_futures=True, ev_net=25.0, hurdle=15.0, atr_15=0.8,
    )


def _engine(enforce: bool):
    cfg = load_config("config/edge.yaml")
    s13 = dataclasses.replace(cfg.sniper_v13, ab_macro_calendar_enforce=enforce)
    return VetoEngine(dataclasses.replace(cfg, sniper_v13=s13))


def test_macro_enforce_flag_off_does_not_change_decision_and_on_vetoes():
    ctx_none = GateContext.create_valid()
    ctx_blk = GateContext.create_valid(macro_phase="BLACKOUT", macro_event="CPI", macro_size_mult=0.0,
                                       macro_block_mr=True, macro_block_breakout=True)
    off = _engine(False)
    a = off.evaluate(_cand(), ctx_none)
    b = off.evaluate(_cand(), ctx_blk)
    assert (a.action, round(float(a.conf_final), 3)) == (b.action, round(float(b.conf_final), 3))
    on = _engine(True)
    d = on.evaluate(_cand(), ctx_blk)
    assert d.passed is False and any("G15M_MACRO_BLACKOUT" in r for r in d.veto_reasons)


def test_flags_default_off():
    s13 = load_config("config/edge.yaml").sniper_v13
    assert s13.ab_basis_eps_v2 is False and s13.ab_macro_calendar_enforce is False


def test_basis_eps_old_vs_new_differ_as_audited():
    from edge.features.indicators import robust_zscore  # noqa: PLC0415
    hist = np.array([0.0, 1.0, -1.0, 0.5, -0.5] * 12, dtype=np.float32)
    z_old, z_new = robust_zscore(4.0, hist, eps=2.5), robust_zscore(4.0, hist, eps=0.5)
    assert abs(z_new) > abs(z_old) and abs(z_new) > 2.5 >= abs(z_old) - 1.0
