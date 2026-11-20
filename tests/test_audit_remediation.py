"""Tests for P0-05 audit remediation: pytest backdoor removal and runtime fail-closed."""

import sys
from unittest.mock import patch

import msgspec
import pytest

from edge.bus.nats_client import AsyncNatsBus
from edge.common.errors import NatsTransportError

# ---------------------------------------------------------------------------
# T1: AsyncNatsBus(env="production") with HAVE_NATS=False must raise
# SystemExit(1) even though pytest is imported (which it always is in tests).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t1_production_bus_no_nats_exits():
    """env='production' + HAVE_NATS=False must sys.exit(1), regardless of pytest in sys.modules."""
    # pytest IS in sys.modules right now — that is exactly the scenario being tested.
    assert "pytest" in sys.modules, "sanity: pytest must be imported"

    bus = AsyncNatsBus(env="production")
    with patch("edge.bus.nats_client.HAVE_NATS", False):
        with pytest.raises(SystemExit) as exc_info:
            await bus.connect()
        assert exc_info.value.code == 1


# ---------------------------------------------------------------------------
# T2: Runtime fail-closed publish/subscribe in production when not connected.
# ---------------------------------------------------------------------------


class DummyMsg(msgspec.Struct):
    value: int = 1


@pytest.mark.asyncio
async def test_t2_publish_raises_when_not_connected_production():
    """publish() on a disconnected production bus must raise NatsTransportError."""
    bus = AsyncNatsBus(env="production")
    bus.nc = None
    bus.is_connected = False

    with pytest.raises(NatsTransportError):
        await bus.publish("test.subject", DummyMsg())


@pytest.mark.asyncio
async def test_t2_subscribe_raises_when_not_connected_production():
    """subscribe() on a disconnected production bus must raise NatsTransportError."""

    async def dummy_handler(data: bytes) -> None:
        pass

    bus = AsyncNatsBus(env="production")
    bus.nc = None
    bus.is_connected = False

    with pytest.raises(NatsTransportError):
        await bus.subscribe("test.subject", dummy_handler)


@pytest.mark.asyncio
async def test_t2_publish_allows_in_memory_for_test_env():
    """publish() on a test-env bus with nc=None should use in-memory path, not raise."""
    bus = AsyncNatsBus(env="test")
    bus.nc = None
    bus.is_connected = True

    # Should NOT raise — falls through to in-memory path
    await bus.publish("test.subject", DummyMsg())


@pytest.mark.asyncio
async def test_t2_subscribe_allows_in_memory_for_test_env():
    """subscribe() on a test-env bus with nc=None should use in-memory path, not raise."""

    async def dummy_handler(data: bytes) -> None:
        pass

    bus = AsyncNatsBus(env="test")
    bus.nc = None
    bus.is_connected = True

    # Should NOT raise — falls through to in-memory registration
    result = await bus.subscribe("test.subject", dummy_handler)
    assert result is dummy_handler
