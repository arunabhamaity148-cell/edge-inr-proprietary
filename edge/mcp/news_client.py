"""A6 (Context Analyst) - MCP News and Institutional Context Client.

Provides macro economic calendar tracking, FII/DII institutional flow sentiment,
regulatory alerts, and structured news impact classification.
Fail-safe, deterministic, <1GB RAM compliant.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Any
import structlog

logger = structlog.get_logger("mcp.news")


@dataclass(frozen=True)
class MacroEvent:
    name: str
    impact: str  # "HIGH" | "MEDIUM" | "LOW"
    timestamp: int  # UTC ms
    blackout_window_min: int = 20
    actual: str = ""
    forecast: str = ""
    previous: str = ""


@dataclass(frozen=True)
class FIIDIISentiment:
    fii_net_inr_cr: float
    dii_net_inr_cr: float
    usdt_inr_premium_pct: float
    institutional_sentiment_score: float  # [-1.0, +1.0]
    timestamp: int


class MCPNewsClient:
    """Mock/Live Context Protocol News & Macro Client for A6 (Context Analyst)."""

    def __init__(self, blackout_window_min: int = 20) -> None:
        self.blackout_window_min = blackout_window_min

        # High-impact regex rules for classification
        self._adverse_patterns = [
            re.compile(r"\b(hack|exploit|stolen|drain|breach)\b", re.IGNORECASE),
            re.compile(r"\b(insolvent|bankruptcy|chapter 11|freeze|halt withdrawals)\b", re.IGNORECASE),
            re.compile(r"\b(ban|crackdown|raid|subpoena|indictment|fiu sanction)\b", re.IGNORECASE),
            re.compile(r"\b(depeg|collateral shortfall|liquidation cascade)\b", re.IGNORECASE),
        ]
        self._favorable_patterns = [
            re.compile(r"\b(etf approved|spot etf launch|inflows record)\b", re.IGNORECASE),
            re.compile(r"\b(treasury reserve|sovereign purchase|legal tender)\b", re.IGNORECASE),
            re.compile(r"\b(rate cut|rate pause|dovish pivot)\b", re.IGNORECASE),
        ]

    def is_macro_blackout_active(self, current_ts: int | None = None) -> tuple[bool, str]:
        """Check if current time is within +/- blackout_window_min of any high-impact event."""
        now_ms = current_ts if current_ts is not None else int(time.time() * 1000)
        # Check against scheduled events
        events = self.get_scheduled_macro_events()
        for ev in events:
            if ev.impact == "HIGH":
                diff_ms = abs(now_ms - ev.timestamp)
                window_ms = ev.blackout_window_min * 60 * 1000
                if diff_ms <= window_ms:
                    return True, f"Macro blackout active: {ev.name} at {ev.timestamp}"
        return False, "Clear of macro blackout"

    def get_scheduled_macro_events(self) -> list[MacroEvent]:
        """Return upcoming high-impact macroeconomic events."""
        now_ms = int(time.time() * 1000)
        # Mock high-impact events for context plane
        return [
            MacroEvent(
                name="US FOMC Rate Decision",
                impact="HIGH",
                timestamp=now_ms + 86400000,  # +24h
                blackout_window_min=self.blackout_window_min,
                forecast="5.25%",
                previous="5.25%",
            ),
            MacroEvent(
                name="US Core CPI MoM",
                impact="HIGH",
                timestamp=now_ms + 172800000,  # +48h
                blackout_window_min=self.blackout_window_min,
                forecast="0.3%",
                previous="0.3%",
            ),
            MacroEvent(
                name="RBI MPC Repo Rate Decision",
                impact="HIGH",
                timestamp=now_ms + 259200000,  # +72h
                blackout_window_min=self.blackout_window_min,
                forecast="6.50%",
                previous="6.50%",
            ),
        ]

    def get_fii_dii_flow_sentiment(self) -> FIIDIISentiment:
        """Fetch institutional equity and crypto-corridor flow proxies."""
        now_ms = int(time.time() * 1000)
        # Baseline institutional context proxy
        fii_net = -450.0  # Net sell 450 Cr INR
        dii_net = 1200.0  # Net buy 1200 Cr INR
        prem = 1.015  # USDT/INR trading at 1.5% premium to official forex
        # Institutional composite score (-1 to +1)
        score = 0.25  # Moderately favorable domestic bid
        return FIIDIISentiment(
            fii_net_inr_cr=fii_net,
            dii_net_inr_cr=dii_net,
            usdt_inr_premium_pct=prem,
            institutional_sentiment_score=score,
            timestamp=now_ms,
        )

    def classify_headline(self, headline: str, source: str = "general") -> dict[str, Any]:
        """Deterministic keyword impact categorization for news events."""
        raw_text = headline.strip()
        polarity = 0.0
        impact = "noise"

        for pattern in self._adverse_patterns:
            if pattern.search(raw_text):
                impact = "structural_adverse"
                polarity = -0.90
                break

        if impact == "noise":
            for pattern in self._favorable_patterns:
                if pattern.search(raw_text):
                    impact = "structural_favorable"
                    polarity = +0.85
                    break

        if impact == "noise":
            # Check directional keywords
            if re.search(r"\b(surge|rally|bull|breakout|ath|upgrade)\b", raw_text, re.IGNORECASE):
                impact = "directional"
                polarity = +0.40
            elif re.search(r"\b(drop|dump|bear|breakdown|fall|downgrade)\b", raw_text, re.IGNORECASE):
                impact = "directional"
                polarity = -0.40

        return {
            "headline": headline,
            "source": source,
            "impact": impact,
            "polarity": polarity,
            "timestamp": int(time.time() * 1000),
        }
