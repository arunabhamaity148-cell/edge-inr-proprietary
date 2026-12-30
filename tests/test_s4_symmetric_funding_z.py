"""S4 scanner and YAML flags are gone; funding-z helper still keeps a signed tail when asked."""
from pathlib import Path

from edge.config import load_config
from edge.strategies.confluence import EWMAStandardizer

ROOT = Path(__file__).resolve().parents[1]


def _series():
    return [0.0001 + 1e-6 * ((i % 7) - 3) for i in range(300)]


def test_s4_module_and_flags_are_removed():
    assert not (ROOT / "edge/strategies/s4_positioning.py").exists()
    yaml_text = (ROOT / "config/edge.yaml").read_text(encoding="utf-8")
    assert "ab_s4_enabled" not in yaml_text
    assert "ab_s4_symmetric_funding_z" not in yaml_text
    cfg = load_config("config/edge.yaml")
    assert not hasattr(cfg.sniper_v13, "ab_s4_enabled")
    assert not hasattr(cfg.sniper_v13, "ab_s4_symmetric_funding_z")


def test_legacy_clip_floors_negative_funding_at_minus_one():
    z = EWMAStandardizer.zscore_latest(_series(), -0.0004, window=1440, sigma_min=1e-5)
    assert z == -1.0


def test_symmetric_clip_keeps_negative_tail_and_positive_side_unchanged():
    neg = EWMAStandardizer.zscore_latest(_series(), -0.0004, window=1440, sigma_min=1e-5, lo=-3.0, hi=3.0)
    assert neg <= -1.85
    pos_legacy = EWMAStandardizer.zscore_latest(_series(), 0.0006, window=1440, sigma_min=1e-5)
    pos_sym = EWMAStandardizer.zscore_latest(_series(), 0.0006, window=1440, sigma_min=1e-5, lo=-3.0, hi=3.0)
    assert pos_legacy == pos_sym
