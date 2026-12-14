"""Audit fix 1.1 / 1.8: stream-create failures are loud; decode errors are visible but rate-limited."""
import asyncio
import logging

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.subjects import JETSTREAM_CMD_MAX_BYTES, JETSTREAM_MAX_BYTES
from edge.common.logger import _RL_STATE, log_decode_error


def test_stream_budget_fits_file_store():
    with open("deploy/nats.conf", encoding="utf-8") as fh:
        conf = fh.read()
    mb = int(next(l for l in conf.splitlines() if "max_file_store" in l).split(":")[1].split("MB")[0])
    assert (JETSTREAM_MAX_BYTES + JETSTREAM_CMD_MAX_BYTES) / 2**20 < mb


class _FailJS:
    async def stream_info(self, name):
        from nats.js.errors import NotFoundError
        raise NotFoundError()

    async def add_stream(self, **kw):
        raise RuntimeError("insufficient storage resources available")


def test_stream_create_failure_logged_as_error(caplog):
    bus = AsyncNatsBus.__new__(AsyncNatsBus)
    bus.js = _FailJS()
    with caplog.at_level(logging.ERROR):
        ok = asyncio.run(bus._ensure_single_stream("EDGE_CMD", ["edge.cmd.>"], 4 << 20, 60))
    assert ok is False
    assert any("could NOT be created" in r.getMessage() for r in caplog.records)


def test_decode_error_rate_limited(caplog):
    _RL_STATE.clear()
    lg = logging.getLogger("t")
    with caplog.at_level(logging.WARNING, logger="t"):
        for _ in range(50):
            log_decode_error(lg, "[X] Tick decode error: boom")
    assert len(caplog.records) == 1
