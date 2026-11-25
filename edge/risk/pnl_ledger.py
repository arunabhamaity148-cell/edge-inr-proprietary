"""EDGE/INR Realized PnL Ledger & Circuit Breaker Sentinel.

Blueprint §3.2, §4.2, R12-R13, P0-09:
- Computes real realized P&L from signed fills, exchange fees, and funding payments.
- Tracks daily (-3%), weekly (-6%), and monthly (-10%) drawdown circuit breakers and consecutive losses.
- Persists all trade outcomes and rolling risk states in SQLite.
- Survives process and machine restarts by restoring state from DB on initialize().
- Automatically detects UTC day/week/month rollovers and resets periods cleanly.
- Drives RiskManager and GateContext.loss_limit_breached.
"""

from __future__ import annotations

import datetime
import logging
import math
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from edge.store.db import get_db_connection

if TYPE_CHECKING:
    from edge.risk.sizing import RiskManager

logger = logging.getLogger("edge.risk.pnl_ledger")


class PnLLedger:
    """Institutional Realized PnL Ledger and Drawdown Circuit Breaker."""

    def __init__(
        self,
        db_path: str | Path = "/var/lib/edge/edge.db",
        daily_loss_limit_pct: float = 0.03,
        weekly_loss_limit_pct: float = 0.06,
        monthly_loss_limit_pct: float = 0.10,
        consecutive_loss_limit: int = 3,
        default_equity_usd: float = 10000.0,
        default_usdt_inr: float = 90.0,
    ):
        self.db_path = Path(db_path)
        self.daily_loss_limit_pct = daily_loss_limit_pct
        self.weekly_loss_limit_pct = weekly_loss_limit_pct
        self.monthly_loss_limit_pct = monthly_loss_limit_pct
        self.consecutive_loss_limit = consecutive_loss_limit
        self.equity_usd = default_equity_usd
        self.default_usdt_inr = (
            float(default_usdt_inr)
            if (math.isfinite(default_usdt_inr) and default_usdt_inr > 0.0)
            else 90.0
        )

        # Realized PnL aggregators
        self.daily_pnl_pct: float = 0.0
        self.weekly_pnl_pct: float = 0.0
        self.monthly_pnl_pct: float = 0.0
        self.consecutive_losses: int = 0

        # Current UTC calendar tracking
        self.current_date: str = ""
        self.current_week: str = ""
        self.current_month: str = ""
        self._update_calendar_keys()

    def _update_calendar_keys(self) -> None:
        """Derive current UTC day, ISO week, and month identifiers."""
        now_dt = datetime.datetime.now(datetime.UTC)
        self.current_date = now_dt.strftime("%Y-%m-%d")
        iso_year, iso_week, _ = now_dt.isocalendar()
        self.current_week = f"{iso_year}-W{iso_week:02d}"
        self.current_month = now_dt.strftime("%Y-%m")

    @classmethod
    def from_config(cls, cfg: Any) -> PnLLedger:
        """Build PnLLedger using live RiskConfig limits and INR->USD equity."""
        risk = getattr(cfg, "risk", None)
        daily = float(getattr(risk, "daily_loss_limit_pct", getattr(risk, "daily_loss_cap_pct", getattr(risk, "max_daily_loss_pct", 0.03))) or 0.03)
        weekly = float(getattr(risk, "weekly_loss_limit_pct", getattr(risk, "weekly_loss_cap_pct", getattr(risk, "max_weekly_loss_pct", 0.06))) or 0.06)
        monthly = float(getattr(risk, "monthly_loss_limit_pct", getattr(risk, "monthly_loss_cap_pct", getattr(risk, "max_monthly_loss_pct", 0.10))) or 0.10)
        consec = int(getattr(risk, "consecutive_loss_limit", getattr(risk, "max_consecutive_losses", 8)) or 8)
        eq_inr = float(getattr(risk, "equity_inr", getattr(risk, "capital_inr", getattr(risk, "account_equity_inr", 500000.0))) or 500000.0)
        fx = float(getattr(risk, "default_usdt_inr", getattr(risk, "usdt_inr", 90.0)) or 90.0)
        eq_usd = round(eq_inr / fx, 2) if fx > 0 else 5555.56
        return cls(
            db_path=cfg.db.path,
            daily_loss_limit_pct=daily,
            weekly_loss_limit_pct=weekly,
            monthly_loss_limit_pct=monthly,
            consecutive_loss_limit=consec,
            default_equity_usd=eq_usd,
            default_usdt_inr=fx,
        )

    def check_rollover(self) -> bool:
        """Detect date/week/month transitions and reset period metrics."""
        now_dt = datetime.datetime.now(datetime.UTC)
        new_date = now_dt.strftime("%Y-%m-%d")
        iso_year, iso_week, _ = now_dt.isocalendar()
        new_week = f"{iso_year}-W{iso_week:02d}"
        new_month = now_dt.strftime("%Y-%m")

        rolled = False
        if new_date != self.current_date:
            logger.info(f"[PNL_LEDGER] Daily rollover: {self.current_date} -> {new_date}. Resetting daily PnL.")
            self.daily_pnl_pct = 0.0
            self.current_date = new_date
            rolled = True

        if new_week != self.current_week:
            logger.info(f"[PNL_LEDGER] Weekly rollover: {self.current_week} -> {new_week}. Resetting weekly PnL.")
            self.weekly_pnl_pct = 0.0
            self.current_week = new_week
            rolled = True

        if new_month != self.current_month:
            logger.info(f"[PNL_LEDGER] Monthly rollover: {self.current_month} -> {new_month}. Resetting monthly PnL.")
            self.monthly_pnl_pct = 0.0
            self.current_month = new_month
            rolled = True

        return rolled

    @property
    def daily_realized_pnl(self) -> float:
        """Daily realized PnL in USD."""
        return self.daily_pnl_pct * self.equity_usd

    async def initialize(self) -> None:
        """Load today's, this week's, and this month's aggregates from SQLite on startup."""
        self._update_calendar_keys()
        try:
            from edge.store.db import Database
            db = Database(self.db_path)
            await db.init_db()
        except Exception as exc:
            logger.debug(f"[PNL_LEDGER] init_db notice: {exc}")

        try:
            async with get_db_connection(self.db_path) as conn:
                # 1. Sum daily PnL pct for today
                cur = await conn.execute(
                    "SELECT COALESCE(SUM(net_pnl_pct), 0.0) FROM pnl_ledger WHERE date_utc = ?;",
                    (self.current_date,),
                )
                row = await cur.fetchone()
                self.daily_pnl_pct = float(row[0]) if row else 0.0

                # 2. Sum weekly PnL pct for this week
                cur = await conn.execute(
                    "SELECT COALESCE(SUM(net_pnl_pct), 0.0) FROM pnl_ledger WHERE week_utc = ?;",
                    (self.current_week,),
                )
                row = await cur.fetchone()
                self.weekly_pnl_pct = float(row[0]) if row else 0.0

                # 3. Sum monthly PnL pct for this month
                cur = await conn.execute(
                    "SELECT COALESCE(SUM(net_pnl_pct), 0.0) FROM pnl_ledger WHERE month_utc = ?;",
                    (self.current_month,),
                )
                row = await cur.fetchone()
                self.monthly_pnl_pct = float(row[0]) if row else 0.0

                # 4. Fetch consecutive losses from risk_state
                cur = await conn.execute("SELECT v FROM risk_state WHERE k = 'consecutive_losses';")
                row = await cur.fetchone()
                self.consecutive_losses = int(row[0]) if row else 0

                logger.info(
                    f"[PNL_LEDGER] Initialized: date={self.current_date}, daily_pnl={self.daily_pnl_pct*100:+.2f}%, "
                    f"weekly_pnl={self.weekly_pnl_pct*100:+.2f}%, monthly_pnl={self.monthly_pnl_pct*100:+.2f}%, "
                    f"consecutive_losses={self.consecutive_losses}, halted={self.is_halted}"
                )
        except Exception as exc:
            logger.error(f"[PNL_LEDGER] Error initializing state from SQLite {self.db_path}: {exc}", exc_info=True)

    async def record_trade(
        self,
        sig_id: str,
        venue: str,
        symbol: str,
        direction: str,
        entry_px: float,
        exit_px: float,
        qty: float,
        fee_usd: float = 0.0,
        funding_usd: float = 0.0,
        initial_sl: float = 0.0,
        equity: float = 0.0,
        fee: float = 0.0,
        usdt_inr: float = 0.0,
    ) -> dict[str, Any]:
        """Compute realized P&L from actual fills/fees and persist to SQLite."""
        if not (
            math.isfinite(entry_px)
            and entry_px > 0.0
            and math.isfinite(exit_px)
            and exit_px > 0.0
            and math.isfinite(qty)
            and qty > 0.0
            and math.isfinite(fee_usd)
            and math.isfinite(fee)
            and math.isfinite(funding_usd)
            and math.isfinite(initial_sl)
            and math.isfinite(equity)
            and math.isfinite(usdt_inr)
        ):
            raise ValueError(
                f"Invalid non-finite or non-positive trade input for #{sig_id}: "
                f"entry_px={entry_px}, exit_px={exit_px}, qty={qty}"
            )

        self.check_rollover()

        eff_fee = fee_usd if fee_usd > 0 else fee
        dir_upper = direction.upper()
        dir_mult = 1.0 if dir_upper == "LONG" else -1.0
        gross_pnl_raw = (exit_px - entry_px) * qty * dir_mult
        sym_u = symbol.upper()
        is_inr = sym_u.endswith("INR") or "_INR" in sym_u or "/INR" in sym_u
        fx = usdt_inr if (math.isfinite(usdt_inr) and usdt_inr > 0.0) else self.default_usdt_inr
        gross_pnl_usd = (gross_pnl_raw / fx) if (is_inr and fx > 0.0) else gross_pnl_raw
        net_pnl_usd = gross_pnl_usd - eff_fee - funding_usd

        eq = equity if equity > 0 else self.equity_usd
        net_pnl_pct = net_pnl_usd / eq if eq > 0 else 0.0

        # R-Multiple calculation against initial risk
        risk_per_unit = abs(entry_px - initial_sl) if initial_sl > 0 else abs(entry_px * 0.015)
        r_mult = round(((exit_px - entry_px) * dir_mult) / risk_per_unit, 2) if risk_per_unit > 0 else 0.0

        # Update running aggregates
        self.daily_pnl_pct += net_pnl_pct
        self.weekly_pnl_pct += net_pnl_pct
        self.monthly_pnl_pct += net_pnl_pct

        if net_pnl_usd < 0:
            self.consecutive_losses += 1
        else:
            self.consecutive_losses = 0

        now_ms = int(time.time() * 1000)
        side_label = "BUY" if dir_upper == "LONG" else "SELL"

        trade_record = {
            "sig_id": sig_id,
            "ts": now_ms,
            "venue": venue,
            "symbol": symbol,
            "side": side_label,
            "entry_px": entry_px,
            "exit_px": exit_px,
            "qty": qty,
            "gross_pnl_usd": gross_pnl_usd,
            "fee_usd": eff_fee,
            "funding_usd": funding_usd,
            "net_pnl_usd": net_pnl_usd,
            "net_pnl_pct": net_pnl_pct,
            "r_multiple": r_mult,
            "date_utc": self.current_date,
            "week_utc": self.current_week,
            "month_utc": self.current_month,
        }

        # Persist to SQLite
        try:
            async with get_db_connection(self.db_path) as conn:
                await conn.execute(
                    """
                    INSERT INTO pnl_ledger (
                        ts, sig_id, venue, symbol, side, entry_px, exit_px, qty,
                        gross_pnl_usd, fee_usd, funding_usd, net_pnl_usd, net_pnl_pct,
                        r_multiple, date_utc, week_utc, month_utc
                    ) VALUES (
                        :ts, :sig_id, :venue, :symbol, :side, :entry_px, :exit_px, :qty,
                        :gross_pnl_usd, :fee_usd, :funding_usd, :net_pnl_usd, :net_pnl_pct,
                        :r_multiple, :date_utc, :week_utc, :month_utc
                    );
                    """,
                    trade_record,
                )
                await conn.execute(
                    "INSERT OR REPLACE INTO risk_state (k, v, updated_at) VALUES ('consecutive_losses', ?, ?);",
                    (str(self.consecutive_losses), now_ms),
                )
                await conn.commit()
                logger.info(
                    f"[PNL_LEDGER] Trade #{sig_id} recorded: net_pnl=${net_pnl_usd:+.2f} ({net_pnl_pct*100:+.2f}%, {r_mult:+.2f}R). "
                    f"Daily={self.daily_pnl_pct*100:+.2f}%, Weekly={self.weekly_pnl_pct*100:+.2f}%, "
                    f"ConsecutiveLosses={self.consecutive_losses}"
                )
        except Exception as exc:
            logger.error(f"[PNL_LEDGER] Failed to persist trade #{sig_id} to SQLite: {exc}", exc_info=True)

        return trade_record

    @property
    def is_daily_halted(self) -> bool:
        """Daily loss limit exceeded (-3.0% equity)."""
        return self.daily_pnl_pct <= -self.daily_loss_limit_pct

    @property
    def is_weekly_halted(self) -> bool:
        """Weekly loss limit exceeded (-6.0% equity)."""
        return self.weekly_pnl_pct <= -self.weekly_loss_limit_pct

    @property
    def is_monthly_halted(self) -> bool:
        """Monthly loss limit exceeded (-10.0% equity)."""
        return self.monthly_pnl_pct <= -self.monthly_loss_limit_pct

    @property
    def is_consecutive_loss_halted(self) -> bool:
        """Consecutive loss count reached threshold."""
        return self.consecutive_losses >= self.consecutive_loss_limit

    async def refresh(self) -> None:
        """Reload live PnL aggregates and consecutive_losses from SQLite with rollover."""
        self.check_rollover()
        try:
            async with get_db_connection(self.db_path) as conn:
                cur = await conn.execute(
                    "SELECT COALESCE(SUM(net_pnl_pct), 0.0) FROM pnl_ledger WHERE date_utc = ?;",
                    (self.current_date,),
                )
                row = await cur.fetchone()
                self.daily_pnl_pct = float(row[0]) if row else 0.0

                cur = await conn.execute(
                    "SELECT COALESCE(SUM(net_pnl_pct), 0.0) FROM pnl_ledger WHERE week_utc = ?;",
                    (self.current_week,),
                )
                row = await cur.fetchone()
                self.weekly_pnl_pct = float(row[0]) if row else 0.0

                cur = await conn.execute(
                    "SELECT COALESCE(SUM(net_pnl_pct), 0.0) FROM pnl_ledger WHERE month_utc = ?;",
                    (self.current_month,),
                )
                row = await cur.fetchone()
                self.monthly_pnl_pct = float(row[0]) if row else 0.0

                cur = await conn.execute("SELECT v FROM risk_state WHERE k = 'consecutive_losses';")
                row = await cur.fetchone()
                self.consecutive_losses = int(row[0]) if row else 0
        except Exception as exc:
            logger.warning(f"[PNL_LEDGER] Refresh error from SQLite: {exc}")

    @property
    def is_halted(self) -> bool:
        """True if ANY circuit breaker loss limit is currently breached."""
        self.check_rollover()
        return (
            self.is_daily_halted
            or self.is_weekly_halted
            or self.is_monthly_halted
            or self.is_consecutive_loss_halted
        )

    def sync_risk_manager(self, rm: RiskManager) -> None:
        """Propagate current P&L state and loss counters into RiskManager."""
        self.check_rollover()
        rm.daily_pnl_pct = self.daily_pnl_pct
        rm.weekly_pnl_pct = self.weekly_pnl_pct
        rm.monthly_pnl_pct = self.monthly_pnl_pct
        rm.consecutive_losses = self.consecutive_losses
