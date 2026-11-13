"""A0 (Orchestrator) - 9-Agent Cognitive Plane Central Orchestrator.

Manages agent topology, heartbeat tracking, status registry, and message routing.
Enforces the fail-closed protocol: if any required agent dies (>90s gap),
A0 broadcasts a degraded status alert to A4 (Risk & Veto Architect).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import time
from typing import Any
import structlog

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Heartbeat, Kill, decode, encode
from edge.bus.subjects import (
    SUBJECT_CMD_KILLSWITCH,
    SUBJECT_HEALTH_BEAT,
    SUBJECT_HEALTH_DEGRADED,
)

logger = structlog.get_logger("bus.orchestrator")


@dataclass
class AgentMetadata:
    agent_id: str  # e.g. "A0", "A1", "A2", "A4", "A5", "A6", "A7", "A8", "A9"
    name: str  # e.g. "Feed Steward", "Risk & Veto Architect"
    node: str  # "VPS-A" | "VPS-B"
    is_critical: bool
    last_heartbeat_ts: int = 0
    rss_kb: int = 0
    status: str = "INITIALIZING"  # "OK" | "DEGRADED" | "DEAD" | "INITIALIZING"


class CognitiveOrchestrator:
    """Agent A0: Cognitive Plane Router and Topology Manager."""

    AGENT_TOPOLOGY: dict[str, dict[str, Any]] = {
        "A0": {"name": "Cognitive Orchestrator", "node": "VPS-B", "critical": True},
        "A1": {"name": "Feed Steward (MCP-CCXT)", "node": "VPS-A", "critical": True},
        "A2": {"name": "Alpha Researcher (S1-S4)", "node": "VPS-A", "critical": True},
        "A4": {"name": "Risk & Veto Architect", "node": "VPS-B", "critical": True},
        "A5": {"name": "Cost Modeler & Execution", "node": "VPS-A", "critical": True},
        "A6": {"name": "Context Analyst (MCP-News)", "node": "VPS-B", "critical": False},
        "A7": {"name": "SRE & Watchdog", "node": "VPS-B", "critical": True},
        "A8": {"name": "Ledger & Trade Tracker", "node": "VPS-B", "critical": True},
        "A9": {"name": "Eval Curator & TG Dispatcher", "node": "VPS-B", "critical": True},
    }

    def __init__(self, nats_client: AsyncNatsBus, heartbeat_timeout_s: float = 90.0) -> None:
        self.nats = nats_client
        self.heartbeat_timeout_s = heartbeat_timeout_s
        self._running = False

        self._agents: dict[str, AgentMetadata] = {}
        for aid, meta in self.AGENT_TOPOLOGY.items():
            self._agents[aid] = AgentMetadata(
                agent_id=aid,
                name=meta["name"],
                node=meta["node"],
                is_critical=meta["critical"],
                last_heartbeat_ts=int(time.time() * 1000),
                status="OK",
            )

    def record_heartbeat(self, agent_id: str, rss_kb: int = 0, status: str = "OK") -> None:
        """Update live status for an agent."""
        now_ms = int(time.time() * 1000)
        if agent_id in self._agents:
            agent = self._agents[agent_id]
            agent.last_heartbeat_ts = now_ms
            agent.rss_kb = rss_kb
            agent.status = status
        else:
            # Map process names (e.g., 'ingest.binance') to canonical agent roles if needed
            matched_id = self._resolve_agent_id(agent_id)
            if matched_id and matched_id in self._agents:
                agent = self._agents[matched_id]
                agent.last_heartbeat_ts = now_ms
                agent.rss_kb = rss_kb
                agent.status = status

    def _resolve_agent_id(self, proc_name: str) -> str | None:
        name = proc_name.lower()
        if "feed" in name or "ingest" in name or "ccxt" in name:
            return "A1"
        if "strategist" in name or "alpha" in name or "scanner" in name:
            return "A2"
        if "veto" in name or "risk" in name:
            return "A4"
        if "cost" in name or "execution" in name:
            return "A5"
        if "news" in name or "context" in name:
            return "A6"
        if "watchdog" in name or "sre" in name or "health" in name:
            return "A7"
        if "tracker" in name or "ledger" in name or "db" in name:
            return "A8"
        if "tg" in name or "curator" in name or "eval" in name:
            return "A9"
        if "orchestrator" in name:
            return "A0"
        return None

    def check_swarm_health(self) -> tuple[bool, list[str]]:
        """Verify that all critical agents are alive within the heartbeat timeout.

        Returns (all_healthy, list_of_dead_agents). Fail-closed.
        """
        now_ms = int(time.time() * 1000)
        timeout_ms = self.heartbeat_timeout_s * 1000
        dead_agents: list[str] = []

        for aid, agent in self._agents.items():
            gap_ms = now_ms - agent.last_heartbeat_ts
            if gap_ms > timeout_ms:
                agent.status = "DEAD"
                if agent.is_critical:
                    dead_agents.append(f"{aid} ({agent.name}) on {agent.node} [gap={gap_ms/1000:.1f}s]")
            elif agent.status == "DEAD":
                agent.status = "OK"

        return len(dead_agents) == 0, dead_agents

    def get_topology_status(self) -> dict[str, Any]:
        """Return full topology snapshot for auditing and Telegram /status."""
        now_ms = int(time.time() * 1000)
        snapshot = {}
        for aid, agent in self._agents.items():
            snapshot[aid] = {
                "name": agent.name,
                "node": agent.node,
                "status": agent.status,
                "critical": agent.is_critical,
                "rss_mb": round(agent.rss_kb / 1024, 1),
                "age_s": round((now_ms - agent.last_heartbeat_ts) / 1000, 1),
            }
        return snapshot

    async def publish_with_timeout(self, subject: str, message: Any, timeout_s: float = 3.0) -> bool:
        """Publish a message over NATS with a strict timeout to prevent hanging agents."""
        try:
            payload = encode(message) if not isinstance(message, bytes) else message
            await asyncio.wait_for(self.nats.publish(subject, payload), timeout=timeout_s)
            return True
        except asyncio.TimeoutError:
            logger.error("nats_publish_timeout", subject=subject, timeout_s=timeout_s)
            return False
        except Exception as exc:
            logger.error("nats_publish_error", subject=subject, error=str(exc))
            return False

    async def route_request_with_timeout(
        self,
        subject: str,
        payload: bytes,
        timeout_s: float = 5.0,
    ) -> bytes | None:
        """Route request-response over NATS with a strict timeout (fail-closed if agent hangs)."""
        if not hasattr(self.nats, "request"):
            logger.warning("nats_request_not_supported")
            return None
        try:
            res = await asyncio.wait_for(self.nats.request(subject, payload, timeout=timeout_s), timeout=timeout_s)
            return res.data if hasattr(res, "data") else bytes(res)
        except asyncio.TimeoutError:
            logger.error("nats_request_timeout_fail_closed", subject=subject, timeout_s=timeout_s)
            return None
        except Exception as exc:
            logger.error("nats_request_exception", subject=subject, error=str(exc))
            return None

    async def run_sentinel_loop(self) -> None:
        """Continuous background loop monitoring agent heartbeats and alerting on failures."""
        self._running = True
        logger.info("cognitive_orchestrator_sentinel_started")

        while self._running:
            try:
                healthy, dead = self.check_swarm_health()
                if not healthy:
                    logger.critical(
                        "critical_agent_dead_fail_closed_alert",
                        dead_agents=dead,
                    )
                    # Broadcast degraded alert over NATS with strict timeout
                    alert = Heartbeat(
                        proc="A0:orchestrator",
                        ts=int(time.time() * 1000),
                        rss_kb=0,
                        lag_ms=0,
                        last_bar_ts=0,
                        status="DEGRADED",
                    )
                    await self.publish_with_timeout(SUBJECT_HEALTH_DEGRADED, alert, timeout_s=3.0)

                await asyncio.sleep(10.0)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("orchestrator_loop_exception", exc_info=True)
                await asyncio.sleep(3.0)

    def stop(self) -> None:
        self._running = False
