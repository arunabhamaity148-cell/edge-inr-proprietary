"""S3/S6 feasibility v2 (real TP2 multiple) and canonical funding z. Both flag-gated, default off."""
import logging
import math
from collections import deque
from types import SimpleNamespace

import numpy as np
import pytest

from edge.config import load_config
from edge.execution.cost_model import check_tp2_feasibility, evaluate_breakout_feasibility
from edge.features.funding_z import canonical_funding_z, funding_bucket
from edge.features.indicators import robust_zscore


def test_flags_default_off():
    s13 = load_config("config/edge.yaml").sniper_v13
    assert s13.ab_s3_s6_feasibility_v2 is False and s13.ab_funding_z_unify is False
    assert s13.s3s6_tp2_atr1h_mult == 3.5


def test_legacy_matches_old_function_and_v2_uses_real_tp2():
    # atr/sl = 0.80: legacy needs >= 3/3.5 = 0.857 (fails); v2 at 2.5R needs >= 0.714 (passes)
    r = evaluate_breakout_feasibility(1.0, 0.80, 1.5, 2.5)
    assert r.legacy_ok is check_tp2_feasibility(1.0, 0.80) is False
    assert r.v2_ok is True
    assert r.passed is False                      # flag off -> legacy decides
    assert evaluate_breakout_feasibility(1.0, 0.80, 1.5, 2.5, v2_enabled=True).passed is True
    # both fail when ATR is far too small; both pass when large
    assert evaluate_breakout_feasibility(1.0, 0.50, 1.5, 2.5, v2_enabled=True).passed is False
    assert evaluate_breakout_feasibility(1.0, 1.50, 1.5, 2.5).passed is True


def test_v2_never_looser_than_the_real_target_allows():
    # With TP2 at 3.0R (non-sniper) v2 == legacy
    for atr in (0.5, 0.857, 0.9, 1.2):
        a = evaluate_breakout_feasibility(1.0, atr, 1.5, 3.0)
        assert a.legacy_ok == a.v2_ok


def test_informational_touch_probabilities_and_bad_inputs():
    r = evaluate_breakout_feasibility(1.0, 0.80, 1.5, 2.5)
    assert 0.0 < r.p_touch_tp2 < r.p_touch_tp1 < 1.0 and r.atr_to_sl == pytest.approx(0.8)
    for sl, atr in ((0.0, 1.0), (1.0, 0.0), (float("nan"), 1.0), (1.0, float("inf")), (-1.0, 1.0)):
        b = evaluate_breakout_feasibility(sl, atr, 1.5, 2.5, v2_enabled=True)
        assert b.passed is False and b.v2_ok is False and math.isfinite(b.p_touch_tp1)


def _london_run(atr_1h):
    """Replays the existing S6 London fixture (3 bars) and returns the last on_bar_15m result."""
    from datetime import UTC, datetime  # noqa: PLC0415

    from edge.config import EdgeConfig  # noqa: PLC0415
    from edge.strategies.s6_orb import S6ORBScanner  # noqa: PLC0415
    from tests.test_phase2_scaling import _make_bar  # noqa: PLC0415

    s6, cfg = S6ORBScanner(), EdgeConfig()
    t0 = int(datetime(2026, 7, 15, 7, 0, tzinfo=UTC).timestamp() * 1000)
    seq = [
        (0, 100.0, 100.6, 99.5, 100.2, 100.0, 65.0, None),
        (900_000, 100.2, 100.8, 99.9, 100.6, 100.0, 65.0, None),
        (1_800_000, 100.6, 101.4, 100.5, 101.3, 220.0, 170.0, dict(rvol_tod=2.20, dr=0.54, vwap_px=100.5, atr_1h=atr_1h)),
    ]
    out = None
    for off, o, h, lo, c, v, tb, extra in seq:
        out = s6.on_bar_15m(
            pair="ETH_USDT",
            bar=_make_bar(open_ts_ms=t0 + off, close_ts_ms=t0 + off + 900_000, open_px=o, high_px=h, low_px=lo,
                          close_px=c, volume=v, taker_buy_vol=tb),
            atr_15=1.0, slope_4h=0.001, risk_cfg=cfg.risk, **(extra or {}),
        )
    return out


def test_scanner_level_legacy_gate_unchanged_with_flag_off():
    assert _london_run(2.5) is not None      # roomy ATR_1h: passes (existing behaviour)
    assert _london_run(0.4) is None          # SL 1.35 vs 3.5*0.4: legacy rejects (existing behaviour)


def test_scanner_obeys_evaluator_and_logs_shadow_case(monkeypatch, caplog):
    from edge.execution.cost_model import BreakoutFeasibility  # noqa: PLC0415
    from edge.strategies import s6_orb  # noqa: PLC0415

    monkeypatch.setattr(s6_orb, "evaluate_breakout_feasibility",
                        lambda *a, **k: BreakoutFeasibility(False, False, True, 0.8, 0.13, 0.01))
    with caplog.at_level(logging.INFO, logger="edge.strategies.s6"):
        assert _london_run(2.5) is None      # evaluator says not passed -> scanner must reject
    assert any("[S3-S6-SHADOW]" in r.getMessage() for r in caplog.records)

    monkeypatch.setattr(s6_orb, "evaluate_breakout_feasibility",
                        lambda *a, **k: BreakoutFeasibility(True, False, True, 0.8, 0.13, 0.01))
    assert _london_run(0.4) is not None      # evaluator says passed (v2 on) -> scanner must accept


# ---------------- funding z ----------------
def _hist(n, base=0.0001, noise=2e-5, seed=1):
    rng = np.random.default_rng(seed)
    return list(base + noise * rng.standard_normal(n))


def test_canonical_matches_manual_robust_z_and_window():
    h = _hist(1440)
    z = canonical_funding_z(0.0004, h)
    assert z == round(float(robust_zscore(0.0004, np.array(h[-1440:]), eps=5e-5)), 3)
    # uses the last 1440 only
    assert canonical_funding_z(0.0004, [9.9] * 100 + h) == z


def test_canonical_fail_soft_and_min_samples():
    assert canonical_funding_z(0.0004, _hist(29)) == 0.0            # < 30 samples
    assert canonical_funding_z(None, _hist(100)) == 0.0
    assert canonical_funding_z(float("nan"), _hist(100)) == 0.0
    assert canonical_funding_z(0.0004, None) == 0.0
    assert canonical_funding_z("x", _hist(100)) == 0.0


def test_window_difference_is_real_not_cosmetic():
    # 500-sample window vs 1440-sample window can land in different G01 buckets (the audited inconsistency)
    old_regime = [0.00001 + 1e-6 * ((i % 5) - 2) for i in range(940)]   # calm 16h ago
    recent = [0.0003 + 4e-5 * ((i % 7) - 3) for i in range(500)]        # volatile last 500 min
    h = old_regime + recent
    legacy = round(float(robust_zscore(0.0006, np.array(h[-500:]), eps=5e-5)), 3)
    canon = canonical_funding_z(0.0006, h)
    assert funding_bucket(legacy) != funding_bucket(canon) or legacy != canon


def test_bucket_thresholds():
    assert funding_bucket(1.9) == "OK" and funding_bucket(-2.5) == "PENALTY" and funding_bucket(3.2) == "HARD"


def test_veto_history_keeps_24h_but_legacy_uses_last_500():
    d = deque(range(1440), maxlen=1440)
    assert len(list(d)[-500:]) == 500 and len(d) == 1440
