"""Zero-shadow production guards: no shadow writers, aligned cache_size, S4 cannot emit."""

from __future__ import annotations

import ast
from pathlib import Path

from edge.config import load_config
from edge.store.db import get_db_connection
from edge.store.sqlite_util import sqlite_cache_size

ROOT = Path(__file__).resolve().parents[1]
SHADOW_MARKERS = (
    "[BASIS-EPS-SHADOW]",
    "[FUNDING-Z-SHADOW]",
    "[MACRO-SHADOW]",
    "[S4-SHADOW]",
    "[S3-S6-SHADOW]",
    "score_v2_shadow.jsonl",
    "shadow_outcomes",
)


def test_shadow_modules_are_removed() -> None:
    assert not (ROOT / "edge/veto/shadow_outcomes.py").exists()
    assert not (ROOT / "edge/scoring/score_v2.py").exists()


def test_runtime_code_has_no_shadow_markers() -> None:
    for path in (ROOT / "edge").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for marker in SHADOW_MARKERS:
            assert marker not in text, f"{path} still contains {marker}"


def test_strategist_does_not_import_s4_scanner() -> None:
    tree = ast.parse((ROOT / "edge/strategist/main.py").read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    assert "edge.strategies.s4_positioning" not in imported
    assert "PositioningFadeScanner" not in imported
    assert "S4 is disabled in code" in (ROOT / "edge/strategist/main.py").read_text(encoding="utf-8")


def test_cache_size_matches_yaml_and_pragma(tmp_path) -> None:
    cfg = load_config("config/edge.yaml")
    assert cfg.db.cache_size == -8000
    assert sqlite_cache_size() == cfg.db.cache_size


async def test_live_connection_uses_configured_cache_size(tmp_path) -> None:
    db_file = tmp_path / "cache.db"
    async with get_db_connection(db_file) as conn:
        row = await (await conn.execute("PRAGMA cache_size;")).fetchone()
    assert row is not None
    assert int(row[0]) == load_config("config/edge.yaml").db.cache_size


def test_vps_b_memory_caps_leave_headroom() -> None:
    units = {
        "nats-tunnel": (20, 32),
        "edge-news": (90, 110),
        "edge-veto": (105, 125),
        "edge-tracker": (180, 220),
        "edge-tg": (170, 210),
        "edge-watchdog": (75, 90),
    }
    total_max = 0
    for name, (high, max_mb) in units.items():
        text = (ROOT / "deploy" / f"{name}.service").read_text(encoding="utf-8")
        assert f"MemoryHigh={high}M" in text
        assert f"MemoryMax={max_mb}M" in text
        assert high < max_mb
        total_max += max_mb
    assert total_max <= 800
