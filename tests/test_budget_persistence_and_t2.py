"""Audit fix 1.2/1.3: T2 does not consume budget when suppressed; budget survives restart."""
import time
from types import SimpleNamespace

from edge.veto.gates import BudgetController
from edge.veto.main import VetoService


def _svc(send_t2: bool):
    s = VetoService.__new__(VetoService)
    s.engine = SimpleNamespace(config=SimpleNamespace(
        sniper_v13=SimpleNamespace(send_t2_to_telegram=send_t2), telegram=None))
    return s


def test_t2_deliverability_follows_flag():
    assert _svc(False)._is_deliverable("FIRE_T1") is True
    assert _svc(False)._is_deliverable("FIRE_T2") is False
    assert _svc(True)._is_deliverable("FIRE_T2") is True


def test_budget_restored_after_restart(tmp_path):
    path = str(tmp_path / "veto_budget.db")
    now = time.time()
    a = BudgetController()
    a.enable_persistence(path)
    a.record_signal("SOLUSDT", "LONG", "S2-SWEEP", ts_s=now - 600)
    a.record_outcome("SOLUSDT", "LONG", "SL_HIT", ts_s=now - 300)
    a.record_outcome("SOLUSDT", "LONG", "SL_HIT", ts_s=now - 200)

    b = BudgetController()           # simulated restart
    assert not b.has_history
    b.enable_persistence(path)
    assert b.has_history and len(b._signals) == 1
    ok, reasons, _ = b.check(pair="SOLUSDT", direction="LONG", strat="S2-SWEEP",
                             q_score=99.0, now_s=now)
    assert not ok and any("24H_SL_LOCK" in r for r in reasons)


def test_persistence_fails_soft(tmp_path):
    bc = BudgetController()
    bc.enable_persistence(str(tmp_path / "no" / "such" / "dir" / "x.db"))
    bc.record_signal("BTCUSDT", "LONG", "S2-SWEEP")   # must not raise
    assert len(bc._signals) == 1
