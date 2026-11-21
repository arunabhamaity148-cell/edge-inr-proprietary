"""Quant & Math Verification Test Suite for Trade Tracker, Cost Modeler & Execution Engine.

Tests:
1. LONG State Transitions: ACTIVE -> TP1_HIT (SL moved to entry) -> TP2_HIT
2. LONG Stop Loss Hit: ACTIVE -> SL_HIT (-1.0R)
3. LONG Breakeven Hit: TP1_HIT -> BE_HIT (0.0R)
4. SHORT State Transitions: ACTIVE -> TP1_HIT -> TP2_HIT, SL_HIT, BE_HIT
5. Zero Division Safety: Flat prices, entry == sl, 0 risk distance
6. Cost Modeler: Fee, Spread, Sqrt Impact, 1% TDS, 31.2% VDA tax drag, Net EV
7. Execution Engine: Market Order Prohibition, Daily Loss Limit Killswitch
"""

import pytest

from edge.bus.schemas import OrderRequest
from edge.config import EdgeConfig
from edge.execution.cost_model import CostModeler
from edge.execution.engine import (
    DailyLossHaltError,
    MarketOrderProhibitedError,
    PaperExecutionEngine,
)
from edge.tracker.state_machine import TradeState, TradeStateMachine


# -------------------------------------------------------------
# 1. LONG State Transitions & Breakeven Shift
# -------------------------------------------------------------
def test_long_tp1_and_breakeven_shift():
    entry = 5000000.0
    sl = 4900000.0  # Risk = 100,000 INR
    tp1 = 5150000.0  # +1.5R gain
    tp2 = 5300000.0  # +3.0R gain

    # Step 1: Price reaches TP1
    res = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=entry,
        initial_sl=sl,
        current_sl=sl,
        tp1=tp1,
        tp2=tp2,
        current_price=5155000.0,
        current_state=TradeState.ACTIVE.value,
    )
    assert res.transitioned is True
    assert res.new_state == TradeState.TP1_HIT.value
    # CRITICAL: SL must move to Entry (Breakeven)
    assert res.new_sl == entry
    assert res.r_multiple >= 1.5
    assert res.is_terminal is False

    # Step 2: From TP1_HIT, price reaches TP2
    res2 = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=entry,
        initial_sl=sl,
        current_sl=res.new_sl,
        tp1=tp1,
        tp2=tp2,
        current_price=5305000.0,
        current_state=TradeState.TP1_HIT.value,
    )
    assert res2.transitioned is True
    assert res2.new_state == TradeState.TP2_HIT.value
    assert res2.new_sl == tp1  # Trailed to TP1
    assert res2.r_multiple >= 3.0


def test_long_breakeven_exit_after_tp1():
    entry = 5000000.0
    sl = 4900000.0
    tp1 = 5150000.0
    tp2 = 5300000.0

    # In TP1_HIT state, current_sl is at entry
    res = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=entry,
        initial_sl=sl,
        current_sl=entry,  # Breakeven SL
        tp1=tp1,
        tp2=tp2,
        current_price=5000000.0,  # Touches entry
        current_state=TradeState.TP1_HIT.value,
    )
    assert res.transitioned is True
    assert res.new_state == TradeState.BE_HIT.value
    assert res.r_multiple == 0.0
    assert res.is_terminal is True


def test_long_stop_loss_hit():
    entry = 5000000.0
    sl = 4900000.0
    tp1 = 5150000.0
    tp2 = 5300000.0

    res = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=entry,
        initial_sl=sl,
        current_sl=sl,
        tp1=tp1,
        tp2=tp2,
        current_price=4895000.0,  # Below SL
        current_state=TradeState.ACTIVE.value,
    )
    assert res.transitioned is True
    assert res.new_state == TradeState.SL_HIT.value
    assert res.r_multiple == -1.0
    assert res.is_terminal is True


# -------------------------------------------------------------
# 2. SHORT State Transitions
# -------------------------------------------------------------
def test_short_tp1_and_breakeven_shift():
    entry = 5000000.0
    sl = 5100000.0  # Risk = 100,000 INR
    tp1 = 4850000.0  # +1.5R gain
    tp2 = 4700000.0  # +3.0R gain

    # Price drops to TP1
    res = TradeStateMachine.evaluate_step(
        direction="SHORT",
        entry_price=entry,
        initial_sl=sl,
        current_sl=sl,
        tp1=tp1,
        tp2=tp2,
        current_price=4845000.0,
        current_state=TradeState.ACTIVE.value,
    )
    assert res.transitioned is True
    assert res.new_state == TradeState.TP1_HIT.value
    assert res.new_sl == entry  # Moved to breakeven
    assert res.r_multiple >= 1.5

    # Price returns to entry -> Breakeven hit
    res_be = TradeStateMachine.evaluate_step(
        direction="SHORT",
        entry_price=entry,
        initial_sl=sl,
        current_sl=entry,
        tp1=tp1,
        tp2=tp2,
        current_price=5000000.0,
        current_state=TradeState.TP1_HIT.value,
    )
    assert res_be.transitioned is True
    assert res_be.new_state == TradeState.BE_HIT.value
    assert res_be.r_multiple == 0.0


# -------------------------------------------------------------
# 3. Zero Division & Edge Case Handling
# -------------------------------------------------------------
def test_zero_risk_distance_handling():
    # If entry == sl, risk distance is zero
    r_mult = TradeStateMachine.calculate_r_multiple(
        direction="LONG",
        entry_price=100.0,
        initial_sl=100.0,
        current_price=110.0,
    )
    assert r_mult == 0.0

    res = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=100.0,
        initial_sl=100.0,
        current_sl=100.0,
        tp1=110.0,
        tp2=120.0,
        current_price=100.0,
        current_state=TradeState.ACTIVE.value,
    )
    assert res.transitioned is True
    assert res.new_state == TradeState.SL_HIT.value


# -------------------------------------------------------------
# 4. Cost Modeler & 31.2% VDA Tax Drag
# -------------------------------------------------------------
def test_cost_modeler_tax_drag_and_viability():
    modeler = CostModeler(
        default_taker_fee_pct=0.0020,  # 0.20% per leg
        tds_rate_pct=0.010,  # 1.0% TDS
        vda_tax_rate_pct=0.312,  # 31.2% tax drag
        min_expected_move_pct=0.015,  # 1.5% min move
    )

    notional = 100000.0  # 1 Lakh INR
    entry = 5000000.0
    tp1 = 5150000.0  # +3.0% move
    spread_bps = 15.0

    breakdown = modeler.evaluate_cost(
        notional_inr=notional,
        entry_price=entry,
        tp1_price=tp1,
        spread_bps=spread_bps,
        adv_1h_inr=5000000.0,
    )

    assert breakdown.is_viable is True
    assert breakdown.gross_target_pct == 0.03
    # Gross profit = 100,000 * 0.03 = 3000 INR
    # VDA tax drag = 3000 * 0.312 = 936 INR
    assert breakdown.tax_drag_inr == 936.0
    # TDS = 1% of 100,000 = 1000 INR
    assert breakdown.tds_inr == 1000.0
    # Net profit must be positive after all friction and taxes
    assert breakdown.net_expected_profit_inr > 0


def test_cost_modeler_rejects_sub_minimum_move():
    modeler = CostModeler(min_expected_move_pct=0.015)
    # 0.5% target move (< 1.5% minimum threshold)
    breakdown = modeler.evaluate_cost(
        notional_inr=100000.0,
        entry_price=5000000.0,
        tp1_price=5025000.0,
        spread_bps=10.0,
    )
    assert breakdown.is_viable is False
    assert "below min threshold" in breakdown.rejection_reason


# -------------------------------------------------------------
# 5. Execution Engine: Strict Rules & Killswitch
# -------------------------------------------------------------
@pytest.mark.asyncio
async def test_paper_engine_prohibits_market_orders():
    config = EdgeConfig(env="paper")
    engine = PaperExecutionEngine(config)

    order = OrderRequest(
        order_id="ORD-001",
        sig_id="2026-001",
        symbol="BTCINR",
        venue="coindcx",
        side="buy",
        order_type="market",  # PROHIBITED
        price=5000000.0,
        qty=0.01,
    )

    with pytest.raises(MarketOrderProhibitedError):
        await engine.execute_order(order)


@pytest.mark.asyncio
async def test_paper_engine_daily_loss_killswitch():
    config = EdgeConfig(env="paper")
    engine = PaperExecutionEngine(config)

    # Starting equity = 500,000 INR. 3% daily loss limit = 15,000 INR
    engine.record_trade_pnl(-16000.0)
    assert engine.check_killswitch() is True

    valid_order = OrderRequest(
        order_id="ORD-002",
        sig_id="2026-002",
        symbol="BTCINR",
        venue="coindcx",
        side="buy",
        order_type="limit",
        price=5000000.0,
        qty=0.01,
    )

    with pytest.raises(DailyLossHaltError):
        await engine.execute_order(valid_order)
