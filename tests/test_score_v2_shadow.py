"""Score v2 is shadow-only: pure, bounded, and never raises into the live veto path."""
import json
from types import SimpleNamespace

from edge.bus.schemas import SubScores
from edge.scoring.calibration import CompositeScorer
from edge.scoring.score_v2 import append_jsonl, compute_shadow_v2
from edge.veto.main import VetoService


def _link_case(counter_trend=True, btc=False, dr=0.0, spread=None):
    cand = SimpleNamespace(sig_id="S2-LONG-LINKUSDT-1", strat="S2-SWEEP", dir="LONG", pair="LINKUSDT",
                           sub_scores=SubScores(setup=1.0, align=0.78, regime=1.0, rail=0.88, news=0.96))
    ll = SimpleNamespace(is_ready=True, btc_reclaim_bull_active=btc, btc_reclaim_bear_active=False, z_btc_5m=0.0)
    ctx = SimpleNamespace(is_counter_trend=counter_trend, btc_lead_lag=ll, directional_delta_ratio=dr,
                          spread_bps=spread, news_intensity=0.0)
    dec = SimpleNamespace(sub_scores=cand.sub_scores, conf_cal=0.95, conf_final=0.95, ts=1, passed=True,
                          action="FIRE_T1", veto_reasons=[])
    return cand, ctx, dec


def test_link_trade_reconstruction_is_gated_and_demoted():
    rec = compute_shadow_v2(*_link_case(), CompositeScorer())
    assert abs(rec["geom_live"] - 0.91) < 0.005          # the 95/100 reconstruction (91.0 + 4 bonus)
    assert rec["geom_v2"] < 0.80
    assert rec["action_v2"] == "VETO_TREND" and rec["effect"] == "VETO_TREND"


def test_confirmed_counter_trend_is_not_trend_vetoed():
    rec = compute_shadow_v2(*_link_case(btc=True, dr=0.30, spread=3.0), CompositeScorer())
    assert rec["action_v2"] != "VETO_TREND"
    assert rec["align_v2"] == 0.80


def test_aligned_trade_unchanged_on_align():
    rec = compute_shadow_v2(*_link_case(counter_trend=False), CompositeScorer())
    assert rec["align_v2"] == rec["align_live"]
    assert rec["action_v2"] != "VETO_TREND"


def test_shadow_hook_never_raises_and_jsonl_rotates(tmp_path):
    svc = VetoService.__new__(VetoService)
    svc.kill_funnel = SimpleNamespace(record=lambda *a, **k: None)
    svc.engine = SimpleNamespace(scorer=None)             # forces an internal failure
    svc._shadow_score_v2(*_link_case())                   # must swallow it

    p = str(tmp_path / "s.jsonl")
    for i in range(30):
        append_jsonl(p, {"i": i, "pad": "x" * 100}, max_bytes=1000)
    assert (tmp_path / "s.jsonl.1").exists()
    with open(p, encoding="utf-8") as fh:
        assert json.loads(fh.readline())["i"] >= 0
