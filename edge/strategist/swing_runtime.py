"""Paper swing runtime for E1/E2. Inactive while every swing flag is false."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import numpy as np

from edge.bus.schemas import Bar, Candidate
from edge.common.instruments import InstrumentRegistry
from collections import deque

from edge.strategies.candidate_util import build_candidate
from edge.strategies.swing_math import (
    E1_TRAIL_ATR_MULT,
    E2_MAX_HOLD_H,
    E2_TRAIL_ATR_MULT,
    bar_close_boundary_ms,
    compute_atr,
    ctrend_score,
    e1_signal,
    e2_rank,
    resample_ohlcv,
    sma,
    trail_stop,
    v2_blocks,
    v4_weekend,
    v7_funding_blocks,
    x3_tight_sl,
)

SWING_1H_CAP = 1400


def swing_flags_on(config: Any) -> bool:
    swing = getattr(config, "edges_swing_2027", None)
    vetoes = getattr(config, "vetoes_swing_2027", None)
    return bool(
        getattr(swing, "e1_donchian_6h_enabled", False)
        or getattr(swing, "e2_ctrend_1d_enabled", False)
        or getattr(vetoes, "v1_venue_basis_shadow", False)
        or getattr(vetoes, "v1_venue_basis_enforce", False)
    )


def _ring_arrays(
    ring: deque[tuple[int, float, float, float, float, float]],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    rows = list(ring)
    ts = np.array([r[0] for r in rows], dtype=np.int64)
    opens = np.array([r[1] for r in rows], dtype=np.float64)
    highs = np.array([r[2] for r in rows], dtype=np.float64)
    lows = np.array([r[3] for r in rows], dtype=np.float64)
    closes = np.array([r[4] for r in rows], dtype=np.float64)
    vols = np.array([r[5] for r in rows], dtype=np.float64)
    return ts, opens, highs, lows, closes, vols


class SwingRuntime:
    def __init__(self, svc: Any) -> None:
        self.svc = svc
        self._rings: dict[str, deque[tuple[int, float, float, float, float, float]]] = {}
        self._e2_day: str = ""
        self._open: dict[str, dict[str, Any]] = {}

    def _enabled(self) -> bool:
        swing = getattr(self.svc.config, "edges_swing_2027", None)
        return bool(
            getattr(swing, "e1_donchian_6h_enabled", False) or getattr(swing, "e2_ctrend_1d_enabled", False)
        )

    def record_1h(self, bar: Bar, norm: str) -> None:
        if not self._enabled():
            return
        if (bar.venue or "").strip().lower() != "binance" or bar.timeframe != "1h":
            return
        ring = self._rings.get(norm)
        if ring is None:
            ring = deque(maxlen=SWING_1H_CAP)
            self._rings[norm] = ring
        if ring and ring[-1][0] == int(bar.open_ts):
            return
        ring.append(
            (
                int(bar.open_ts),
                float(bar.open),
                float(bar.high),
                float(bar.low),
                float(bar.close),
                float(bar.volume),
            )
        )

    async def on_live_1h(self, bar: Bar, norm: str) -> None:
        if not self._enabled():
            return
        if (bar.venue or "").strip().lower() != "binance" or bar.timeframe != "1h":
            return
        boundary = bar_close_boundary_ms(int(bar.close_ts or 0))
        hour = datetime.fromtimestamp(boundary / 1000.0, tz=timezone.utc).hour
        swing = self.svc.config.edges_swing_2027
        if bool(getattr(swing, "e1_donchian_6h_enabled", False)) and hour in (6, 12, 18):
            await self._eval_e1(bar, norm, boundary)
        if bool(getattr(swing, "e2_ctrend_1d_enabled", False)) and hour == 8 and norm == "btc_usdt":
            await self._eval_e2(bar, boundary)
        await self._manage_open(bar, norm, boundary, hour)

    def _history(self, norm: str) -> dict[str, np.ndarray] | None:
        ring = self._rings.get(norm)
        if ring is None or len(ring) < 30:
            return None
        ts, opens, highs, lows, closes, vols = _ring_arrays(ring)
        return {"ts": ts, "o": opens, "h": highs, "l": lows, "c": closes, "v": vols}

    async def _eval_e1(self, bar: Bar, norm: str, boundary: int) -> None:
        hist = self._history(norm)
        btc = self._history("btc_usdt")
        if hist is None or btc is None:
            self.svc.kill_funnel.record("E1-DONCHIAN", "E1_SKIP_WARMUP")
            return
        k6 = resample_ohlcv(hist["ts"], hist["o"], hist["h"], hist["l"], hist["c"], hist["v"], 6, 0)
        d1 = resample_ohlcv(btc["ts"], btc["o"], btc["h"], btc["l"], btc["c"], btc["v"], 24, 0)
        if len(k6["c"]) < 201 or len(d1["c"]) < 50:
            self.svc.kill_funnel.record("E1-DONCHIAN", "E1_SKIP_WARMUP")
            return
        atr = compute_atr(k6["h"], k6["l"], k6["c"], 14)
        sma200 = sma(k6["c"], 200)
        btc_sma = sma(d1["c"], 50)
        funding = float(self.svc._latest_funding.get(norm, 0.0) or 0.0)
        setup = e1_signal(
            highs=k6["h"],
            lows=k6["l"],
            closes=k6["c"],
            atr=float(atr[-1]),
            sma200=float(sma200[-1]),
            btc_close=float(d1["c"][-1]),
            btc_sma50=float(btc_sma[-1]),
            funding=funding,
            close_ts_ms=int(k6["close_ts"][-1]) - 1,
        )
        if setup is None:
            self.svc.kill_funnel.record("E1-DONCHIAN", "E1_SKIP_NO_SETUP")
            return
        if int(k6["close_ts"][-1]) != boundary:
            self.svc.kill_funnel.record("E1-DONCHIAN", "E1_SKIP_INCOMPLETE_6H")
            return
        await self._emit(bar, norm, "E1-DONCHIAN", setup, boundary)

    async def _eval_e2(self, bar: Bar, boundary: int) -> None:
        day = datetime.fromtimestamp(boundary / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
        if self._e2_day == day:
            return
        self._e2_day = day
        btc = self._history("btc_usdt")
        if btc is None:
            self.svc.kill_funnel.record("E2-CTREND", "E2_SKIP_WARMUP")
            return
        btc_d = resample_ohlcv(btc["ts"], btc["o"], btc["h"], btc["l"], btc["c"], btc["v"], 24, 8)
        if len(btc_d["c"]) < 51:
            self.svc.kill_funnel.record("E2-CTREND", "E2_SKIP_WARMUP")
            return
        btc_sma = sma(btc_d["c"], 50)
        if not (float(btc_d["c"][-1]) > float(btc_sma[-1])):
            self.svc.kill_funnel.record("E2-CTREND", "E2_SKIP_BTC_REGIME")
            return
        scores: dict[str, float] = {}
        frames: dict[str, dict[str, np.ndarray]] = {}
        for norm, ring in self._rings.items():
            hist = self._history(norm)
            if hist is None:
                continue
            daily = resample_ohlcv(hist["ts"], hist["o"], hist["h"], hist["l"], hist["c"], hist["v"], 24, 8)
            if len(daily["c"]) < 51 or int(daily["close_ts"][-1]) != boundary:
                continue
            scores[norm] = ctrend_score(daily["c"])
            frames[norm] = daily
        ranked = e2_rank(scores)
        if not ranked:
            self.svc.kill_funnel.record("E2-CTREND", "E2_SKIP_NO_SCORE")
            return
        self.svc._e2_top5 = {sym for sym, _sc in ranked[:5]}
        emitted = 0
        for norm, score in ranked[:2]:
            if score <= 0.50:
                self.svc.kill_funnel.record("E2-CTREND", "E2_SKIP_CTREND_LOW")
                continue
            daily = frames[norm]
            atr = compute_atr(daily["h"], daily["l"], daily["c"], 14)
            px = float(daily["c"][-1])
            atr_v = float(atr[-1])
            if not np.isfinite(atr_v) or px <= 0.0:
                self.svc.kill_funnel.record("E2-CTREND", "E2_SKIP_ATR")
                continue
            sl_pct = max(0.040, min(0.090, (2.2 * atr_v) / px))
            setup = {
                "dir": "LONG",
                "entry": px,
                "sl": px * (1.0 - sl_pct),
                "sl_pct": sl_pct,
                "atr": atr_v,
                "max_hold_h": E2_MAX_HOLD_H,
            }
            fake = Bar(
                venue="binance",
                symbol=norm.upper().replace("_", ""),
                timeframe="1h",
                open_ts=int(bar.open_ts),
                close_ts=int(bar.close_ts),
                open=px,
                high=px,
                low=px,
                close=px,
                volume=float(bar.volume),
                is_closed=True,
            )
            await self._emit(fake, norm, "E2-CTREND", setup, boundary)
            emitted += 1
        if emitted == 0:
            self.svc.kill_funnel.record("E2-CTREND", "E2_SKIP_NO_RANK")

    async def _emit(self, bar: Bar, norm: str, strat: str, setup: dict[str, Any], boundary: int) -> None:
        vetoes = getattr(self.svc.config, "vetoes_swing_2027", None)
        if bool(getattr(vetoes, "v4_weekend_gate_enabled", False)) and v4_weekend(boundary - 1):
            self.svc.kill_funnel.record(strat, "V4_SKIP_WEEKEND")
            return
        if bool(getattr(vetoes, "v2_swing_min_sl_floor", False)) and v2_blocks(float(setup["sl_pct"])):
            self.svc.kill_funnel.record(strat, "V2_SKIP_SL_FLOOR")
            return
        if bool(getattr(vetoes, "v7_funding_carry_gate", False)):
            rate = float(self.svc._latest_funding.get(norm, float("nan")))
            side = 1 if setup["dir"] == "LONG" else -1
            interval = float(InstrumentRegistry.get_funding_interval_h(norm, venue="binance") or 8)
            if v7_funding_blocks(side, rate, interval, boundary - 1, int(setup["max_hold_h"])):
                self.svc.kill_funnel.record(strat, "V7_SKIP_FUNDING")
                return
        if bool(getattr(vetoes, "v5_swing_max_open_enabled", False)):
            cap = 3 if strat.startswith("E1") else 2
            opened = await self._open_count(strat)
            if opened is None:
                self.svc.kill_funnel.record(strat, "V5_SKIP_DB_UNAVAILABLE")
                return
            if opened >= cap:
                self.svc.kill_funnel.record(strat, "V5_SKIP_MAX_OPEN")
                return
        use_x2 = strat.startswith("E2") or bool(
            getattr(self.svc.config.edges_swing_2027, "e1_use_x2_partial_be", False)
        )
        cand = build_candidate(
            strat=strat,
            pair=bar.symbol,
            direction=str(setup["dir"]),
            entry=float(setup["entry"]),
            sl=float(setup["sl"]),
            tp1_r=2.0,
            tp2_r=3.0,
            ttl_s=21600 if strat.startswith("E1") else 86400,
            max_hold_h=int(setup["max_hold_h"]),
            reason=f"{strat} paper swing",
            now_ms=boundary,
            risk_cfg=self.svc.config.risk,
            atr_15=float(setup["atr"]),
            feature_vector=[float(setup["sl_pct"]), float(setup["atr"])],
        )
        if cand is None:
            self.svc.kill_funnel.record(strat, "E_SKIP_B0_OR_GEOMETRY")
            return
        if use_x2:
            cand = _with_partial(cand)
        else:
            cand = _without_partial(cand)
        ring_15 = self.svc._get_bar_ring(f"binance:{norm}:15m")
        ring_1h = self.svc._get_bar_ring(f"binance:{norm}:1h")
        await self.svc._process_and_publish_candidate(
            cand,
            bar,
            norm,
            ring_15.tail(ring_15.n),
            ring_1h.tail(ring_1h.n),
        )
        self._open[cand.sig_id] = {
            "strat": strat,
            "norm": norm,
            "dir": setup["dir"],
            "entry": float(setup["entry"]),
            "sl": float(setup["sl"]),
            "risk": abs(float(setup["entry"]) - float(setup["sl"])),
            "peak": float(setup["entry"]),
            "opened_ms": boundary,
            "max_hold_h": int(setup["max_hold_h"]),
            "mfe": 0.0,
            "be_moved": False,
        }

    async def _open_count(self, strat: str) -> int | None:
        path = getattr(getattr(self.svc.config, "db", None), "path", "")
        if not path:
            return None
        try:
            from edge.store.db import Database

            db = Database(str(path))
            rows = await db.get_active_signals()
        except Exception:
            return None
        prefix = "E1" if strat.startswith("E1") else "E2"
        return sum(1 for row in rows if str(row.get("strat_id") or "").upper().startswith(prefix))

    async def _manage_open(self, bar: Bar, norm: str, boundary: int, hour: int) -> None:
        if not self._open:
            return
        hist = self._history(norm)
        for sig_id, pos in list(self._open.items()):
            if pos["norm"] != norm:
                continue
            side = 1 if pos["dir"] == "LONG" else -1
            held_h = (boundary - int(pos["opened_ms"])) / 3_600_000.0
            px = float(bar.close)
            r_now = side * (px - float(pos["entry"])) / max(float(pos["risk"]), 1e-12)
            pos["mfe"] = max(float(pos["mfe"]), r_now)
            if side == 1:
                pos["peak"] = max(float(pos["peak"]), px)
            else:
                pos["peak"] = min(float(pos["peak"]), px)
            new_sl = None
            reason = ""
            use_x2 = pos["strat"].startswith("E2") or bool(
                getattr(self.svc.config.edges_swing_2027, "e1_use_x2_partial_be", False)
            )
            if use_x2 and (not pos["be_moved"]) and hour % 4 == 0 and r_now >= 1.25:
                be = float(pos["entry"]) + side * 0.15 * float(pos["risk"])
                if (side == 1 and be > float(pos["sl"])) or (side == -1 and be < float(pos["sl"])):
                    new_sl = be
                    reason = "X2_BE"
                pos["be_moved"] = True
            trail_ok = (pos["strat"].startswith("E1") and hour in (0, 6, 12, 18)) or (
                pos["strat"].startswith("E2") and hour == 8
            )
            if trail_ok and hist is not None:
                hours = 6 if pos["strat"].startswith("E1") else 24
                offset = 0 if hours == 6 else 8
                frame = resample_ohlcv(hist["ts"], hist["o"], hist["h"], hist["l"], hist["c"], hist["v"], hours, offset)
                if len(frame["c"]) >= 15:
                    atr = compute_atr(frame["h"], frame["l"], frame["c"], 14)
                    mult = E1_TRAIL_ATR_MULT if hours == 6 else E2_TRAIL_ATR_MULT
                    trailed = trail_stop(
                        side=side,
                        peak_close=float(pos["peak"]),
                        atr=float(atr[-1]),
                        mult=mult,
                        current_sl=float(new_sl or pos["sl"]),
                        risk_px=float(pos["risk"]),
                    )
                    if trailed is not None:
                        new_sl = trailed
                        reason = "X1_TRAIL"
            if pos["strat"].startswith("E1") and held_h >= 0.40 * float(pos["max_hold_h"]) and r_now < 0.50 and float(pos["mfe"]) < 1.0:
                tight = x3_tight_sl(side, float(pos["entry"]), float(pos["risk"]), float(new_sl or pos["sl"]))
                if tight is not None:
                    new_sl = tight
                    reason = "X3_TIGHTEN"
            exit_reason = ""
            if held_h >= float(pos["max_hold_h"]):
                exit_reason = "TIME"
            if pos["strat"].startswith("E2") and hour == 8:
                top5 = getattr(self.svc, "_e2_top5", set())
                if top5 and norm not in top5:
                    exit_reason = "RANK_DROP"
                btc = self._history("btc_usdt")
                if btc is not None:
                    daily = resample_ohlcv(btc["ts"], btc["o"], btc["h"], btc["l"], btc["c"], btc["v"], 24, 8)
                    if len(daily["c"]) >= 51:
                        btc_sma = sma(daily["c"], 50)
                        if float(daily["c"][-1]) < float(btc_sma[-1]) and float(daily["c"][-2]) < float(btc_sma[-2]):
                            exit_reason = "BTC_REGIME"
            if exit_reason:
                await self._publish_manage(sig_id, sl=float(pos["sl"]), action="CLOSE", reason=exit_reason)
                self._open.pop(sig_id, None)
                continue
            if new_sl is not None:
                pos["sl"] = float(new_sl)
                await self._publish_manage(sig_id, sl=float(new_sl), action="SL", reason=reason)

    async def _publish_manage(self, sig_id: str, *, sl: float, action: str, reason: str) -> None:
        bus = getattr(self.svc, "bus", None)
        if bus is None or not hasattr(bus, "publish"):
            return
        payload = {"sig_id": sig_id, "sl": sl, "action": action, "reason": reason, "ts": int(time.time() * 1000)}
        import json

        try:
            await bus.publish("edge.swing.manage", json.dumps(payload).encode("utf-8"))
        except Exception:
            self.svc.kill_funnel.record("SWING", "SWING_MANAGE_PUBLISH_FAIL")


def _with_partial(cand: Candidate) -> Candidate:
    import msgspec

    return msgspec.structs.replace(cand, tp_pct=[0.40, 0.60, 0.0], tp=[cand.tp[0], 0.0, 0.0])


def _without_partial(cand: Candidate) -> Candidate:
    import msgspec

    return msgspec.structs.replace(cand, tp_pct=[0.0, 0.0, 0.0], tp=[0.0, 0.0, 0.0])


async def apply_v1_venue_gate(svc: Any, cand: Candidate, norm: str) -> bool:
    """Return True if the candidate may continue. Shadow never blocks."""
    vetoes = getattr(svc.config, "vetoes_swing_2027", None)
    shadow = bool(getattr(vetoes, "v1_venue_basis_shadow", False))
    enforce = bool(getattr(vetoes, "v1_venue_basis_enforce", False))
    if not shadow and not enforce:
        return True
    now = time.time()
    cdx = float(svc._latest_price.get(f"coindcx:{norm}", 0.0) or 0.0)
    bnc = float(svc._latest_price.get(f"binance:{norm}", 0.0) or 0.0)
    cdx_ts = float(svc._latest_price_ts.get(f"coindcx:{norm}", 0.0) or 0.0)
    bnc_ts = float(svc._latest_price_ts.get(f"binance:{norm}", 0.0) or 0.0)
    fresh = cdx > 0.0 and bnc > 0.0 and (now - cdx_ts) <= 30.0 and (now - bnc_ts) <= 30.0
    adverse_bps = 0.0
    if fresh:
        if cand.dir.upper() == "LONG":
            adverse_bps = (cdx - bnc) / bnc * 10000.0
        else:
            adverse_bps = (bnc - cdx) / bnc * 10000.0
    depth = getattr(svc, "_latest_depth_5bps", {}).get(norm)
    depth_txt = "unavailable" if depth is None else f"{float(depth):.2f}"
    logger = __import__("logging").getLogger("edge.strategist")
    logger.info(
        "[V1] %s %s basis_bps=%.2f depth_5bps=%s fresh=%s delta=not_polled",
        cand.sig_id,
        cand.strat,
        adverse_bps,
        depth_txt,
        fresh,
    )
    if not enforce:
        return True
    if not fresh:
        svc.kill_funnel.record(cand.strat, "V1_SKIP_VENUE_STALE")
        return False
    if adverse_bps > 10.0:
        svc.kill_funnel.record(cand.strat, "V1_SKIP_ADVERSE_BASIS")
        return False
    notional = float(getattr(cand, "notional_inr", 0.0) or 0.0)
    if depth is None:
        svc.kill_funnel.record(cand.strat, "V1_SKIP_DEPTH_5BPS_UNAVAILABLE")
        return False
    if float(depth) < 5.0 * notional:
        svc.kill_funnel.record(cand.strat, "V1_SKIP_DEPTH")
        return False
    return True
