"""EDGE/INR NATS Subjects Map.

Finalized subject topology and JetStream retention parameters.
Single Source of Truth (SSOT) matching Blueprint §1.6.
"""

from dataclasses import dataclass
from typing import Final

# Core NATS & JetStream Subject Names
SUBJECT_SIGNAL_CANDIDATE: Final[str] = "edge.signal.candidate"
SUBJECT_VETO_DECISION: Final[str] = "edge.veto.decision"
SUBJECT_NEWS_EVENT: Final[str] = "edge.news.event"
SUBJECT_HEALTH_BEAT: Final[str] = "edge.health.beat"
SUBJECT_HEALTH_DEGRADED: Final[str] = "edge.health.degraded"
SUBJECT_CMD_KILLSWITCH: Final[str] = "edge.cmd.killswitch"
SUBJECT_CMD_RISK_OVERRIDE: Final[str] = "edge.cmd.risk_override"
SUBJECT_JOURNAL_ACK: Final[str] = "edge.journal.ack"
SUBJECT_TRACKER_EVENT: Final[str] = "edge.tracker.event"
SUBJECT_EXECUTION_ORDER: Final[str] = "edge.execution.order"
SUBJECT_EXECUTION_FILL: Final[str] = "edge.execution.fill"
SUBJECT_KILL_FUNNEL: Final[str] = "edge.telemetry.kill_funnel"

# SNIPER v2 Futures Subject Topology (RESEARCH_AND_OPTIMIZATION_REPORT §4.1)
SUBJECT_V2_TICK_PREFIX: Final[str] = "v2.tick."  # Core NATS, drop-on-overflow
SUBJECT_V2_MARK_PREFIX: Final[str] = "v2.mark."  # Core NATS
SUBJECT_V2_DEPTH_PREFIX: Final[str] = "v2.depth."  # Core NATS
SUBJECT_V2_FEATURE_PREFIX: Final[str] = "v2.feature."  # Core NATS
SUBJECT_V2_FUNDING_PREFIX: Final[str] = "v2.funding."  # JS durable
SUBJECT_V2_OI_PREFIX: Final[str] = "v2.oi."  # JS durable
SUBJECT_V2_LIQ_PREFIX: Final[str] = "v2.liq."  # JS durable
SUBJECT_V2_SIGNAL: Final[str] = "v2.signal"  # JS durable
SUBJECT_V2_VETO: Final[str] = "v2.veto"  # JS durable
SUBJECT_V2_RISK_LEDGER: Final[str] = "v2.risk.ledger"  # JS durable
SUBJECT_V2_TRADE_EVENT: Final[str] = "v2.trade.event"  # JS durable

# JetStream Configuration (Blueprint §1.6 & §1.3, R16)
JETSTREAM_STREAM_NAME: Final[str] = "EDGE"
JETSTREAM_SUBJECTS: Final[list[str]] = [
    "edge.signal.>",
    "edge.veto.>",
    "edge.news.>",
    "edge.tracker.>",
    "edge.execution.>",
    "edge.journal.>",
    "edge.telemetry.>",
    "v2.signal",
    "v2.veto",
    "v2.trade.event",
    "v2.risk.ledger",
    "v2.funding.>",
    "v2.oi.>",
    "v2.liq.>",
]
JETSTREAM_MAX_BYTES: Final[int] = 48 * 1024 * 1024  # 48 MB cap (+4 MB EDGE_CMD must fit in nats.conf max_file_store)
JETSTREAM_MAX_AGE_DEFAULT_S: Final[int] = 86400  # 24 hours max age default

# Dedicated JetStream stream for operator commands (killswitch/risk override) with 7-day retention
JETSTREAM_CMD_STREAM_NAME: Final[str] = "EDGE_CMD"
JETSTREAM_CMD_SUBJECTS: Final[list[str]] = [
    "edge.cmd.>",
]
JETSTREAM_CMD_MAX_BYTES: Final[int] = 4 * 1024 * 1024  # 4 MB cap
JETSTREAM_CMD_MAX_AGE_S: Final[int] = 604800  # 7 days max age


@dataclass(frozen=True)
class SubjectMeta:
    """Metadata describing NATS inter-process transport semantics."""

    subject: str
    description: str
    publisher: str
    subscriber: str
    jetstream: bool
    retention_s: int  # 0 for Core NATS; positive seconds for JetStream
    backpressure_limit: int = 0  # 0 = unlimited / standard buffer


# Complete Subject SSOT Map
SUBJECT_MAP: Final[dict[str, SubjectMeta]] = {
    SUBJECT_SIGNAL_CANDIDATE: SubjectMeta(
        subject=SUBJECT_SIGNAL_CANDIDATE,
        description="Candidate signals (~2 KB JSON) emitted by Strategist (P4)",
        publisher="P4:strategist",
        subscriber="P7:veto",
        jetstream=True,
        retention_s=3600,  # 1 hour
        backpressure_limit=50,  # Queue depth > 50 triggers OVERLOAD_VETO
    ),
    SUBJECT_VETO_DECISION: SubjectMeta(
        subject=SUBJECT_VETO_DECISION,
        description="Veto clearance decision, calibrated score, and audit hash",
        publisher="P7:veto",
        subscriber="P8:tg.bridge, P9:watchdog",
        jetstream=True,
        retention_s=86400,  # 24 hours
    ),
    SUBJECT_NEWS_EVENT: SubjectMeta(
        subject=SUBJECT_NEWS_EVENT,
        description="Filtered, polarity-scored news events from sentiment engine",
        publisher="P6:sentiment",
        subscriber="P7:veto",
        jetstream=True,
        retention_s=86400,  # 24 hours
    ),
    SUBJECT_HEALTH_BEAT: SubjectMeta(
        subject=SUBJECT_HEALTH_BEAT,
        description="Process heartbeat (RSS, lag_ms, last_bar_ts) every 90s",
        publisher="all",
        subscriber="P9:watchdog",
        jetstream=False,  # Core NATS (no JetStream overhead)
        retention_s=0,
    ),
    SUBJECT_HEALTH_DEGRADED: SubjectMeta(
        subject=SUBJECT_HEALTH_DEGRADED,
        description="Degraded state / RSS warning alert (>85% MemoryMax)",
        publisher="all",
        subscriber="P9:watchdog",
        jetstream=False,  # Core NATS
        retention_s=0,
    ),
    SUBJECT_CMD_KILLSWITCH: SubjectMeta(
        subject=SUBJECT_CMD_KILLSWITCH,
        description="Emergency kill-switch broadcast (HALT or RESUME)",
        publisher="P8:tg.bridge, P9:watchdog",
        subscriber="P4:strategist, P7:veto",
        jetstream=True,
        retention_s=604800,  # 7 days
    ),
    SUBJECT_CMD_RISK_OVERRIDE: SubjectMeta(
        subject=SUBJECT_CMD_RISK_OVERRIDE,
        description="Risk size override multiplier broadcast (/size command)",
        publisher="P8:tg.bridge",
        subscriber="P4:strategist",
        jetstream=True,
        retention_s=604800,  # 7 days
    ),
    SUBJECT_KILL_FUNNEL: SubjectMeta(
        subject=SUBJECT_KILL_FUNNEL,
        description="Remote Strategist kill-funnel telemetry flush to Gate DB",
        publisher="P4:strategist",
        subscriber="P7:veto",
        jetstream=True,
        retention_s=86400,  # 24 hours
    ),
    SUBJECT_JOURNAL_ACK: SubjectMeta(
        subject=SUBJECT_JOURNAL_ACK,
        description="Human trade acks (/fill, /sl, /tp, /cancel)",
        publisher="P8:tg.bridge",
        subscriber="P9:watchdog",
        jetstream=True,
        retention_s=2592000,  # 30 days
    ),
    SUBJECT_TRACKER_EVENT: SubjectMeta(
        subject=SUBJECT_TRACKER_EVENT,
        description="Trade state transitions (ACTIVE, TP1, TP2, SL, BE, EXPIRED)",
        publisher="A8:tracker",
        subscriber="A9:eval_curator, P8:tg.bot, A5:execution",
        jetstream=True,
        retention_s=604800,  # 7 days
    ),
    SUBJECT_EXECUTION_ORDER: SubjectMeta(
        subject=SUBJECT_EXECUTION_ORDER,
        description="Execution order requests (Limit/IOC)",
        publisher="A4:veto, P8:tg.bot",
        subscriber="A5:execution",
        jetstream=True,
        retention_s=86400,  # 24 hours
    ),
    SUBJECT_EXECUTION_FILL: SubjectMeta(
        subject=SUBJECT_EXECUTION_FILL,
        description="Execution order fill reports",
        publisher="A5:execution",
        subscriber="A8:tracker, P8:tg.bot",
        jetstream=True,
        retention_s=604800,  # 7 days
    ),
    SUBJECT_V2_SIGNAL: SubjectMeta(
        subject=SUBJECT_V2_SIGNAL,
        description="v2 Futures Candidate signals emitted by A2",
        publisher="A2:strategist",
        subscriber="A4:veto",
        jetstream=True,
        retention_s=86400,
    ),
    SUBJECT_V2_VETO: SubjectMeta(
        subject=SUBJECT_V2_VETO,
        description="v2 Futures Veto decisions and audit Merkle hashes",
        publisher="A4:veto",
        subscriber="A9:tg, A7:watchdog",
        jetstream=True,
        retention_s=86400,
    ),
    SUBJECT_V2_TRADE_EVENT: SubjectMeta(
        subject=SUBJECT_V2_TRADE_EVENT,
        description="v2 Futures Trade state machine transitions",
        publisher="A8:tracker",
        subscriber="A9:tg, A0:orchestrator",
        jetstream=True,
        retention_s=604800,
    ),
    SUBJECT_V2_RISK_LEDGER: SubjectMeta(
        subject=SUBJECT_V2_RISK_LEDGER,
        description="v2 Portfolio risk ledger and sigma_d governor updates",
        publisher="A0:orchestrator",
        subscriber="A4:veto, A8:tracker",
        jetstream=True,
        retention_s=604800,
    ),
}


def get_subject_meta(subject: str) -> SubjectMeta | None:
    """Retrieve metadata for a known NATS subject."""
    meta = SUBJECT_MAP.get(subject)
    if meta is not None:
        return meta

    # Match dynamic v2 stream prefixes
    if subject.startswith((SUBJECT_V2_FUNDING_PREFIX, SUBJECT_V2_OI_PREFIX, SUBJECT_V2_LIQ_PREFIX)):
        return SubjectMeta(
            subject=subject,
            description="Dynamic v2 Futures Stream",
            publisher="ingest/strategist",
            subscriber="veto/tracker",
            jetstream=True,
            retention_s=86400,
        )
    if subject.startswith((SUBJECT_V2_TICK_PREFIX, SUBJECT_V2_MARK_PREFIX, SUBJECT_V2_DEPTH_PREFIX, SUBJECT_V2_FEATURE_PREFIX, "v2.bar.", "edge.bar.")):
        return SubjectMeta(
            subject=subject,
            description="High-frequency market data",
            publisher="ingest/features",
            subscriber="features/strategist/veto",
            jetstream=False,
            retention_s=0,
        )
    return None
