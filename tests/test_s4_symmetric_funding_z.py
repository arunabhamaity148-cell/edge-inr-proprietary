"""Audit fix 1.5: signed funding z must keep its negative tail; flag defaults off."""
from edge.config import load_config
from edge.strategies.confluence import EWMAStandardizer


def _series():
    return [0.0001 + 1e-6 * ((i % 7) - 3) for i in range(300)]


def test_legacy_clip_floors_negative_funding_at_minus_one():
    z = EWMAStandardizer.zscore_latest(_series(), -0.0004, window=1440, sigma_min=1e-5)
    assert z == -1.0  # legacy behaviour: S4 can never see |z| >= 1.85 on this side


def test_symmetric_clip_keeps_negative_tail_and_positive_side_unchanged():
    neg = EWMAStandardizer.zscore_latest(_series(), -0.0004, window=1440, sigma_min=1e-5, lo=-3.0, hi=3.0)
    assert neg <= -1.85
    pos_legacy = EWMAStandardizer.zscore_latest(_series(), 0.0006, window=1440, sigma_min=1e-5)
    pos_sym = EWMAStandardizer.zscore_latest(_series(), 0.0006, window=1440, sigma_min=1e-5, lo=-3.0, hi=3.0)
    assert pos_legacy == pos_sym


def test_flag_defaults_off():
    cfg = load_config()
    assert cfg.sniper_v13.ab_s4_symmetric_funding_z is False
