"""PR16: S7 must run from the real 5m bar entry point."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from edge.bus.schemas import Bar, encode
from edge.config import load_config
from edge.strategist.main import StrategistService


def _bar(*, venue: str = "binance", timeframe: str = "5m", symbol: str = "BTCUSDT") -> Bar:
    return Bar(
        venue=venue,
        symbol=symbol,
        timeframe=timeframe,
        open_ts=1_767_000_000_000,
        close_ts=1_767_000_299_999,
        open=100.0,
        high=100.4,
        low=99.6,
        close=100.1,
        volume=12.0,
        taker_buy_vol=6.0,
        is_closed=True,
    )


def _svc(*, s7: bool) -> StrategistService:
    cfg = load_config("config/edge.yaml")
    cfg = replace(cfg, edges_2027=replace(cfg.edges_2027, s7_cascade_enabled=s7))
    svc = StrategistService(AsyncMock(), cfg)
    svc.paused = False
    svc._bootstrapping = False
    return svc


def _s7_reasons(svc: StrategistService) -> list[str]:
    return [stage for (_day, strat, stage) in svc.kill_funnel.snapshot() if strat == "S7-CASCADE"]


def _other_strategy_reasons(svc: StrategistService) -> list[str]:
    return [
        f"{strat}:{stage}"
        for (_day, strat, stage) in svc.kill_funnel.snapshot()
        if strat in {"S1-BASIS", "S3-COIL", "S5-VWAP", "S6-ORB"}
    ]


@pytest.mark.asyncio
async def test_on_bar_msg_5m_records_s7_stale_when_flag_on() -> None:
    svc = _svc(s7=True)
    await svc.on_bar_msg(encode(_bar()))
    assert "S7_SKIP_LIQ_STREAM_STALE" in _s7_reasons(svc)
    assert _other_strategy_reasons(svc) == []


@pytest.mark.asyncio
async def test_process_bar_5m_records_nothing_s7_when_flag_off() -> None:
    svc = _svc(s7=False)
    await svc._process_bar(_bar(), silent_mode=False)
    assert _s7_reasons(svc) == []
    assert _other_strategy_reasons(svc) == []


@pytest.mark.asyncio
async def test_15m_and_coindcx_5m_do_not_record_s7() -> None:
    svc = _svc(s7=True)
    await svc._process_bar(_bar(timeframe="15m"), silent_mode=False)
    await svc._process_bar(_bar(venue="coindcx", symbol="B-BTC_USDT"), silent_mode=False)
    assert _s7_reasons(svc) == []
