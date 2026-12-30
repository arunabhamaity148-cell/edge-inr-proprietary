"""Slim Telegram command menu. Hidden aliases stay registered on the dispatcher."""

from __future__ import annotations

SLIM_BOT_COMMANDS: tuple[tuple[str, str], ...] = (
    ("status", "System health, RAM, ticks, heartbeats"),
    ("positions", "Active paper-tracked signals and live R"),
    ("pnl", "Paper PnL, win rate, R at card prices"),
    ("why", "Latest signal or veto diagnosis"),
    ("pause", "Soft halt new signals"),
    ("resume", "Resume signals"),
    ("kill", "Emergency halt"),
    ("close", "Optional manual close override"),
)

HIDDEN_ALIAS_COMMANDS: tuple[str, ...] = (
    "start",
    "help",
    "vetolog",
    "calib",
    "fill",
    "tp",
    "sl",
    "skip",
    "cancel",
    "confirm",
    "size",
    "liquidate",
    "diagnose",
    "funnel",
)


def slim_command_names() -> tuple[str, ...]:
    return tuple(name for name, _desc in SLIM_BOT_COMMANDS)
