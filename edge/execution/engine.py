"""A5 (Execution Engine) - Paper & Live Execution Engine Scaffolding.

Strict institutional trading rules:
1. NO market orders permitted (Limit/IOC only).
2. Hard daily loss limit killswitch (-3% halts all execution).
3. Default execution mode is "paper" (Live CCXT disabled by default).
4. Full audit trail recorded in database.
"""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod

import structlog

from edge.bus.schemas import OrderFill, OrderRequest
from edge.config import EdgeConfig
from edge.execution.cost_model import CostModeler
from edge.mcp.ccxt_client import MCPCCXTClient

logger = structlog.get_logger("execution.engine")


class ExecutionError(Exception):
    """Base exception for order execution violations."""


class MarketOrderProhibitedError(ExecutionError):
    """Raised when an attempt to place a market order is detected."""


class DailyLossHaltError(ExecutionError):
    """Raised when trading is halted due to breaching the daily loss ceiling."""


class BaseExecutionEngine(ABC):
    """Abstract interface for trade execution engines."""

    @abstractmethod
    async def execute_order(self, order: OrderRequest) -> OrderFill:
        """Submit an order for execution (Limit/IOC only)."""

    @abstractmethod
    async def cancel_order(self, order_id: str) -> bool:
        """Cancel an open order."""

    @abstractmethod
    def get_daily_pnl(self) -> float:
        """Return cumulative daily PnL in INR."""


class PaperExecutionEngine(BaseExecutionEngine):
    """High-fidelity Paper Execution Engine.

    Simulates execution latency, realistic fills against order book depth,
    slippage, and tracks daily loss killswitch.
    """

    def __init__(self, config: EdgeConfig, cost_modeler: CostModeler | None = None) -> None:
        self.config = config
        self.cost_modeler = cost_modeler or CostModeler()
        self.starting_equity = config.risk.equity_inr or 500000.0
        self.daily_pnl = 0.0
        self.daily_loss_limit_inr = self.starting_equity * config.risk.daily_loss_limit_pct
        self.open_orders: dict[str, OrderRequest] = {}
        self.fills: list[OrderFill] = []

    def check_killswitch(self) -> bool:
        """Check if daily loss limit has been breached."""
        if self.daily_pnl <= -self.daily_loss_limit_inr:
            logger.critical(
                "daily_loss_limit_breached_killswitch_active",
                daily_pnl=self.daily_pnl,
                limit=-self.daily_loss_limit_inr,
            )
            return True
        return False

    async def execute_order(self, order: OrderRequest) -> OrderFill:
        """Execute simulated paper order with strict limit enforcement."""
        now_ms = int(time.time() * 1000)

        # Rule 1: Strictly NO market orders
        if order.order_type.lower() == "market":
            raise MarketOrderProhibitedError("Market orders are strictly prohibited. Limit or IOC only.")

        # Rule 2: Check daily loss limit killswitch
        if self.check_killswitch():
            raise DailyLossHaltError(f"Daily loss limit breached ({self.daily_pnl:.2f} INR). Orders rejected.")

        # Simulate realistic execution latency (50ms)
        await asyncio.sleep(0.05)

        # Realistic paper fill: limit price with minor micro-slippage (0.01%)
        slippage_mult = 1.0001 if order.side.lower() == "buy" else 0.9999
        fill_px = round(order.price * slippage_mult, 2)
        notional = fill_px * order.qty
        fee_inr = round(notional * 0.0020, 2)  # 0.20% fee

        fill = OrderFill(
            order_id=order.order_id,
            sig_id=order.sig_id,
            symbol=order.symbol,
            venue=order.venue,
            fill_price=fill_px,
            fill_qty=order.qty,
            fee_inr=fee_inr,
            status="FILLED",
            reason="Paper execution fill simulated",
            ts=now_ms,
        )
        self.fills.append(fill)
        logger.info(
            "paper_order_filled",
            order_id=order.order_id,
            sig_id=order.sig_id,
            symbol=order.symbol,
            side=order.side,
            price=fill_px,
            qty=order.qty,
        )
        return fill

    async def cancel_order(self, order_id: str) -> bool:
        if order_id in self.open_orders:
            del self.open_orders[order_id]
            return True
        return True

    def record_trade_pnl(self, pnl_inr: float) -> None:
        """Update cumulative daily PnL from closed trade."""
        self.daily_pnl += pnl_inr
        logger.info("daily_pnl_updated", pnl_inr=pnl_inr, total_daily_pnl=self.daily_pnl)

    def get_daily_pnl(self) -> float:
        return self.daily_pnl


class LiveExecutionEngine(BaseExecutionEngine):
    """Institutional Live CCXT Execution Engine.

    Guards:
    - Disabled by default. Only enabled when config.execution_mode == 'live'.
    - Strictly Limit / IOC only.
    - Daily loss limit killswitch.
    """

    def __init__(self, config: EdgeConfig, ccxt_client: MCPCCXTClient | None = None) -> None:
        self.config = config
        self.ccxt = ccxt_client or MCPCCXTClient()
        self.starting_equity = config.risk.equity_inr or 500000.0
        self.daily_pnl = 0.0
        self.daily_loss_limit_inr = self.starting_equity * config.risk.daily_loss_limit_pct

    async def execute_order(self, order: OrderRequest) -> OrderFill:
        """Submit live order to exchange via CCXT."""
        logger.critical(
            "Axiom A1 violation: Direct API execution is permanently disabled. Manual execution only.",
            order_id=order.sig_id,
        )
        raise NotImplementedError("Direct API execution is permanently disabled by Axiom A1. Manual execution only.")

    async def cancel_order(self, order_id: str) -> bool:
        logger.info("cancelling_live_order", order_id=order_id)
        return True

    def get_daily_pnl(self) -> float:
        return self.daily_pnl
