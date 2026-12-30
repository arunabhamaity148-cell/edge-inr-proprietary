"""Milestone 7: news false-positive, stale RSS replay, budget cold-start, news heartbeat."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock

import pytest

from edge.bus.schemas import Candidate, NewsEvent, SubScores, encode
from edge.config import load_config
from edge.news.harvester import NewsHarvester
from edge.news.lexer import NewsLexer
from edge.veto.gates import GateContext, VetoEngine
from edge.veto.main import VetoLedger, VetoService


def test_bare_investigation_headline_is_not_structural_adverse() -> None:
    res = NewsLexer.analyze(
        "India names CoinSwitch in $5 billion crypto foreign exchange investigation"
    )
    assert res.is_structural_adverse is False
    assert res.impact != "structural_adverse"


def test_exchange_investigation_still_structural_adverse() -> None:
    res = NewsLexer.analyze("SEC investigation into Binance exchange reserve practices")
    assert res.is_structural_adverse is True
    assert res.impact == "structural_adverse"


def test_hack_headline_still_structural_adverse() -> None:
    res = NewsLexer.analyze("FBI Investigates Hack That Stole Code From Google AI Model")
    assert res.is_structural_adverse is True


@pytest.mark.asyncio
async def test_stale_rss_item_is_not_emitted() -> None:
    published: list[NewsEvent] = []

    async def _cb(event: NewsEvent) -> None:
        published.append(event)

    harvester = NewsHarvester(on_event_cb=_cb, mock_mode=False)
    stale_ts = time.time() - (3.0 * 3600.0)
    event = await harvester.process_headline(
        title="Coinbase confirms $87.5M loss from Christmas Day exploit",
        src="cointelegraph_rss",
        domain="cointelegraph.com",
        published_ts_s=stale_ts,
    )
    assert event is None
    assert published == []


@pytest.mark.asyncio
async def test_fresh_rss_item_keeps_publish_timestamp() -> None:
    published: list[NewsEvent] = []

    async def _cb(event: NewsEvent) -> None:
        published.append(event)

    harvester = NewsHarvester(on_event_cb=_cb, mock_mode=False)
    pub_ts = time.time() - 120.0
    event = await harvester.process_headline(
        title="Major exchange suffers security breach draining $50M",
        src="coindesk_rss",
        domain="coindesk.com",
        published_ts_s=pub_ts,
    )
    assert event is not None
    assert event.ts == int(pub_ts * 1000)
    assert published and published[0].ts == event.ts


def test_parse_feed_items_reads_pubdate() -> None:
    xml = """<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <item>
        <title>Fresh headline</title>
        <pubDate>Wed, 30 Dec 2026 08:09:35 +0000</pubDate>
      </item>
    </channel></rss>"""
    items = NewsHarvester._parse_feed_items(xml)
    assert len(items) == 1
    assert items[0][0] == "Fresh headline"
    assert items[0][1] is not None


def test_budget_enforced_on_cold_start() -> None:
    cfg = load_config("config/edge.yaml")
    engine = VetoEngine(cfg)
    cand = Candidate(
        sig_id="M7-BUDGET-1",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S2-SWEEP",
        ver="1.0",
        entry_lo=100.0,
        entry_hi=100.2,
        sl=98.5,
        tp=[102.0, 104.0, 0.0],
        tp_pct=[0.5, 0.5, 0.0],
        risk_pct=0.005,
        notional_inr=5000.0,
        conf_raw=0.50,
        sub_scores=SubScores(setup=0.90, align=0.88, regime=0.86, rail=0.88, news=0.95),
        ttl_s=900,
        max_hold_h=4.0,
        reason="budget cold start",
        is_futures=True,
        ev_net=25.0,
        hurdle=12.0,
    )
    ctx = GateContext.create_valid(enforce_budget=True, is_dead_zone=False)
    decision = engine.evaluate(cand, ctx)
    assert decision.passed is False
    assert any("BUDGET_Q_FLOOR" in r or "G08_BUDGET" in r or "BUDGET_" in r for r in decision.veto_reasons)


@pytest.mark.asyncio
async def test_expired_adverse_news_does_not_rearm_on_replay() -> None:
    cfg = load_config("config/edge.yaml")
    bus = AsyncMock()
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    ledger.db_path = None
    svc = VetoService(engine, ledger, bus)
    old_ts_ms = int((time.time() - 3600.0) * 1000)
    news = NewsEvent(
        id="NE-OLD",
        ts=old_ts_ms,
        src="coindesk_rss",
        domain="coindesk.com",
        tier="T1",
        impact="structural_adverse",
        pol=-0.90,
        vel_10m=1,
        asset="GLOBAL",
        ttl_min=15,
        title="Major exchange suffers security breach draining $50M",
    )
    await svc.on_news_msg(encode(news))
    assert svc._adverse_news_assets == {}


@pytest.mark.asyncio
async def test_missing_news_heartbeat_fails_closed_after_grace() -> None:
    cfg = load_config("config/edge.yaml")
    bus = AsyncMock()
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    ledger.db_path = None
    svc = VetoService(engine, ledger, bus)
    now = time.time()
    svc._start_time = now - 120.0
    for proc in ("P1:ingest.binance", "P2:ingest.coindcx", "P3:features", "P4:strategist", "P7:veto"):
        svc._agent_heartbeats[proc] = now
    cand = Candidate(
        sig_id="M7-NEWS-HB",
        ts=int(now * 1000),
        venue="coindcx",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S2-SWEEP",
        ver="1.0",
        entry_lo=100.0,
        entry_hi=100.2,
        sl=98.5,
        tp=[102.0, 104.0, 0.0],
        tp_pct=[0.5, 0.5, 0.0],
        risk_pct=0.005,
        notional_inr=5000.0,
        conf_raw=0.90,
        sub_scores=SubScores(setup=0.90, align=0.88, regime=0.86, rail=0.88, news=0.95),
        ttl_s=900,
        max_hold_h=4.0,
        reason="news heartbeat",
        is_futures=True,
        ev_net=25.0,
        hurdle=12.0,
    )
    ctx = svc._build_context(cand)
    assert ctx.agent_heartbeat_dead is True
    assert "P6:news" in ctx.dead_agents
