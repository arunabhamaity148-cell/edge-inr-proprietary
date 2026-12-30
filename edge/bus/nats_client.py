"""EDGE/INR Async NATS Client & Transport Wrapper.

Provides:
- Resilient connection management with exponential backoff & jitter.
- JetStream publishing & subscribing with msgspec serialization.
- Built-in Mock / in-memory event bus fallback when live nats-server is offline (Blueprint §1.1, §1.6).
"""

import asyncio
import logging
import os
import random
import sys
import time
from collections import defaultdict, deque
from collections.abc import Callable, Coroutine
from typing import Any

import msgspec

from edge.common.loop import setup_event_loop

setup_event_loop()

from edge.bus.schemas import encode
from edge.bus.subjects import (
    JETSTREAM_CMD_MAX_AGE_S,
    JETSTREAM_CMD_MAX_BYTES,
    JETSTREAM_CMD_STREAM_NAME,
    JETSTREAM_CMD_SUBJECTS,
    JETSTREAM_MAX_AGE_DEFAULT_S,
    JETSTREAM_MAX_BYTES,
    JETSTREAM_STREAM_NAME,
    JETSTREAM_SUBJECTS,
    SubjectMeta,
    get_subject_meta,
)
from edge.common.errors import NatsTransportError

logger = logging.getLogger("edge.nats")

try:
    import nats
    from nats.aio.client import Client as NATSClient
    from nats.errors import MsgAlreadyAckdError, NotJSMessageError
    from nats.js import JetStreamContext
    HAVE_NATS = True
except ImportError:
    HAVE_NATS = False
    NATSClient = Any  # type: ignore
    JetStreamContext = Any  # type: ignore
    NotJSMessageError = Exception  # type: ignore
    MsgAlreadyAckdError = Exception  # type: ignore


def nats_subject_matches(pattern: str, subject: str) -> bool:
    """NATS subject wildcard matching algorithm:
    - '*' matches exactly one token.
    - '>' matches one or more remaining tokens at the end.
    """
    if pattern == subject or pattern == ">":
        return True
    pat_tokens = pattern.split(".")
    sub_tokens = subject.split(".")

    for i, p in enumerate(pat_tokens):
        if p == ">":
            return True
        if i >= len(sub_tokens):
            return False
        if p != "*" and p != sub_tokens[i]:
            return False

    return len(pat_tokens) == len(sub_tokens)


class AsyncNatsBus:
    """Production NATS transport wrapper supporting JetStream and Core NATS."""

    def __init__(
        self,
        url: str = "nats://127.0.0.1:4222",
        reconnect_delay_s: float = 2.0,
        max_reconnect_attempts: int = 60,
        connect_timeout_s: float = 5.0,
        env: str | None = None,
        nkey_seed: str | None = None,
        tls_ca: str | None = None,
        tls_cert: str | None = None,
        tls_key: str | None = None,
    ):
        self.url = url
        self.reconnect_delay_s = reconnect_delay_s
        self.max_reconnect_attempts = max_reconnect_attempts
        self.connect_timeout_s = connect_timeout_s
        self.env = env or os.getenv("EDGE_ENV", "production")
        self.nkey_seed = nkey_seed
        self.tls_ca = tls_ca
        self.tls_cert = tls_cert
        self.tls_key = tls_key
        self.nc: NATSClient | None = None
        self.js: JetStreamContext | None = None
        self.is_connected = False
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._extra_subs: list[Any] = []

        # In-memory subscription registry for mock/offline fallback
        self._in_memory_subs: dict[str, list[Callable[[bytes], Coroutine[Any, Any, Any]]]] = defaultdict(list)
        self._in_memory_retained: dict[str, bytes] = {}

    def _on_bg_task_done(self, task: asyncio.Task[Any]) -> None:
        self._bg_tasks.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.error(f"[NATS] In-memory callback task failed: {exc}", exc_info=exc)

    async def connect(self) -> bool:
        """Connect to NATS cluster with retry and exponential backoff."""
        is_test_mode = self.env in ("test", "backtest")
        if not HAVE_NATS:
            if is_test_mode:
                logger.warning("[NATS] 'nats-py' not installed or unavailable. Operating in in-memory simulation mode.")
                self.is_connected = True
                return True
            else:
                self.is_connected = False
                logger.critical("[NATS] 'nats-py' not installed in production. Failing closed.")
                sys.exit(1)

        attempt = 0
        connect_timeout = 0.5 if is_test_mode else self.connect_timeout_s
        max_attempts = 1 if is_test_mode else self.max_reconnect_attempts
        connect_kwargs: dict[str, Any] = {
            "servers": [self.url],
            "connect_timeout": connect_timeout,
            "max_reconnect_attempts": -1 if self.env not in ("test", "backtest") else 1,
            "reconnect_time_wait": self.reconnect_delay_s,
            "error_cb": self._on_error,
            "disconnected_cb": self._on_disconnected,
            "reconnected_cb": self._on_reconnected,
            "closed_cb": self._on_closed,
        }
        if self.nkey_seed:
            connect_kwargs["nkeys_seed"] = self.nkey_seed
        if self.tls_cert and self.tls_key:
            import ssl
            tls_ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
            if self.tls_ca:
                tls_ctx.load_verify_locations(self.tls_ca)
            tls_ctx.load_cert_chain(self.tls_cert, self.tls_key)
            connect_kwargs["tls"] = tls_ctx

        while attempt < max_attempts:
            try:
                self.nc = await nats.connect(**connect_kwargs)
                self.js = self.nc.jetstream()
                self.is_connected = True
                logger.info(f"[NATS] Connected to {self.url}")
                await self._ensure_stream()
                return True
            except Exception as e:
                attempt += 1
                if is_test_mode:
                    break
                backoff = min(self.reconnect_delay_s * (1.5 ** attempt), 30.0) + random.uniform(0, 0.5)
                logger.warning(f"[NATS] Connection attempt {attempt} failed: {e}. Retrying in {backoff:.1f}s...")
                await asyncio.sleep(backoff)

        if is_test_mode:
            logger.warning("[NATS] Connection failed in test mode. Falling back to in-memory bus.")
            self.is_connected = True
            return True
        else:
            self.is_connected = False
            logger.critical(f"[NATS] Connect failed: Exhausted {self.max_reconnect_attempts} reconnect attempts in {self.env}. Failing closed.")
            sys.exit(1)

    async def _ensure_single_stream(
        self,
        name: str,
        subjects: list[str],
        max_bytes: int,
        max_age: int,
    ) -> bool:
        """Create or update a JetStream stream. Returns True on success; failures are logged at ERROR."""
        if not self.js:
            return False
        from nats.js.errors import NotFoundError

        try:
            try:
                info = await self.js.stream_info(name)
            except NotFoundError:
                await self.js.add_stream(
                    name=name,
                    subjects=subjects,
                    max_bytes=max_bytes,
                    max_age=max_age,
                    storage="file",
                )
                logger.info("[NATS] Created JetStream stream '%s' (max_bytes=%d).", name, max_bytes)
                return True
            cfg = getattr(info, "config", None)
            existing_subjects = list(getattr(cfg, "subjects", None) or [])
            existing_max_bytes = getattr(cfg, "max_bytes", None)
            existing_max_age = getattr(cfg, "max_age", None)
            if (
                set(existing_subjects) != set(subjects)
                or existing_max_bytes != max_bytes
                or existing_max_age != max_age
            ):
                logger.info(
                    "[NATS] Updating JetStream stream '%s' config for subject/retention drift.",
                    name,
                )
                await self.js.update_stream(
                    name=name,
                    subjects=subjects,
                    max_bytes=max_bytes,
                    max_age=max_age,
                    storage="file",
                )
            return True
        except Exception as e:
            logger.error(
                "[NATS] JetStream stream '%s' could NOT be created/updated: %s "
                "(check max_file_store in nats.conf vs sum of stream max_bytes)",
                name,
                e,
            )
            return False

    async def _ensure_stream(self) -> None:
        """Ensure JetStream EDGE and EDGE_CMD streams exist and stay synced (Blueprint §1.6)."""
        if not self.js:
            return
        await self._ensure_single_stream(
            name=JETSTREAM_STREAM_NAME,
            subjects=JETSTREAM_SUBJECTS,
            max_bytes=JETSTREAM_MAX_BYTES,
            max_age=JETSTREAM_MAX_AGE_DEFAULT_S,
        )
        await self._ensure_single_stream(
            name=JETSTREAM_CMD_STREAM_NAME,
            subjects=JETSTREAM_CMD_SUBJECTS,
            max_bytes=JETSTREAM_CMD_MAX_BYTES,
            max_age=JETSTREAM_CMD_MAX_AGE_S,
        )

    async def publish(self, subject: str, message: msgspec.Struct) -> None:
        """Serialize and publish an EDGE msgspec Struct to NATS or in-memory bus."""
        meta: SubjectMeta | None = get_subject_meta(subject)
        payload = bytes(message) if isinstance(message, (bytes, bytearray)) else encode(message)

        # Live NATS connection path
        if self.nc and self.nc.is_connected:
            try:
                if meta and meta.jetstream and self.js:
                    await asyncio.wait_for(self.js.publish(subject, payload), timeout=5.0)
                else:
                    await asyncio.wait_for(self.nc.publish(subject, payload), timeout=5.0)
                return
            except Exception as e:
                logger.error(f"[NATS] Publish error on {subject}: {e}")
                raise NatsTransportError(f"Failed to publish to {subject}: {e}") from e

        if self.env not in ("test", "backtest"):
            if self.nc is None or getattr(self.nc, "is_closed", False):
                self.is_connected = False
            logger.warning(f"[NATS] Publish attempted while reconnecting/disconnected in {self.env} on {subject}.")
            raise NatsTransportError(f"NATS not connected in {self.env} while publishing to {subject}")

        # In-memory delivery path (for tests, local simulation, or offline fallback)
        self._in_memory_retained[subject] = payload
        callbacks: list[Callable[[bytes], Coroutine[Any, Any, Any]]] = []
        for pat, handlers in self._in_memory_subs.items():
            if nats_subject_matches(pat, subject):
                callbacks.extend(handlers)

        for cb in callbacks:
            try:
                t = asyncio.create_task(cb(payload))
                self._bg_tasks.add(t)
                t.add_done_callback(self._on_bg_task_done)
            except Exception as err:
                logger.error(f"[IN_MEMORY_BUS] Error executing callback on {subject}: {err}")

    async def request(
        self,
        subject: str,
        payload: bytes | msgspec.Struct = b"",
        timeout: float = 2.0,
    ) -> bytes:
        """Send a Core NATS request-reply message and return the response bytes."""
        raw = bytes(payload) if isinstance(payload, (bytes, bytearray)) else encode(payload)

        if self.nc and self.nc.is_connected:
            try:
                msg = await asyncio.wait_for(self.nc.request(subject, raw, timeout=timeout), timeout=timeout + 0.5)
                return bytes(getattr(msg, "data", b"") or b"")
            except Exception as e:
                logger.error(f"[NATS] Request error on {subject}: {e}")
                raise NatsTransportError(f"Failed request to {subject}: {e}") from e

        if self.env not in ("test", "backtest"):
            raise NatsTransportError(f"NATS not connected in {self.env} while requesting {subject}")

        for pat, handlers in self._in_memory_subs.items():
            if nats_subject_matches(pat, subject) and handlers:
                res = await asyncio.wait_for(handlers[0](raw), timeout=timeout)
                if isinstance(res, (bytes, bytearray)):
                    return bytes(res)
                return b""
        return b""

    async def subscribe(
        self,
        subject: str,
        handler: Callable[[bytes], Coroutine[Any, Any, Any]],
        queue: str | None = None,
        deliver_policy: Any = None,
        stream: str | None = None,
    ) -> Any:
        """Subscribe to a subject, with automatic decoding support and optional JetStream deliver_policy."""
        if self.nc and self.nc.is_connected:
            async def _msg_handler(msg: Any) -> None:
                res = await handler(msg.data)
                reply = getattr(msg, "reply", "") or ""
                if (
                    isinstance(res, (bytes, bytearray))
                    and isinstance(reply, str)
                    and reply
                    and not reply.startswith("$JS.ACK.")
                    and hasattr(msg, "respond")
                ):
                    try:
                        await msg.respond(bytes(res))
                    except Exception as resp_err:
                        logger.warning(f"[NATS] Failed to send reply on {getattr(msg, 'subject', subject)}: {resp_err}")
                    return

                # Safely acknowledge JetStream messages that support ACK.
                # In nats-py, Msg.ack() is present on all messages, but calling it on standard
                # Core NATS messages raises NotJSMessageError ('nats: not a JetStream message').
                # JetStream ACK reply subjects start with '$JS.ACK.'.
                if hasattr(msg, "ack") and isinstance(reply, str) and reply.startswith("$JS.ACK."):
                    try:
                        await msg.ack()
                    except (NotJSMessageError, MsgAlreadyAckdError) as ack_err:
                        logger.debug(f"[NATS] Msg already acked or non-JS: {ack_err}")
                    except Exception as err:
                        logger.debug(f"[NATS] JetStream ack failed on {getattr(msg, 'subject', subject)}: {err}")

            if self.js and deliver_policy is not None:
                try:
                    from nats.js.api import DeliverPolicy
                    dp = (
                        DeliverPolicy.LAST
                        if str(deliver_policy).lower() in ("last", "deliverpolicy.last")
                        else deliver_policy
                    )
                    js_kwargs: dict[str, Any] = {"deliver_policy": dp}
                    if queue:
                        js_kwargs["queue"] = queue
                    if stream:
                        js_kwargs["stream"] = stream

                    # Deduplicate brief dual delivery between JetStream replay/push and Core NATS fallback
                    recent_payloads: deque[tuple[bytes, float]] = deque(maxlen=32)

                    async def _dedup_msg_handler(msg: Any) -> None:
                        data_bytes = bytes(getattr(msg, "data", b"") or b"")
                        now_m = time.monotonic()
                        # Ack JS message even if duplicate
                        reply = getattr(msg, "reply", "") or ""
                        for prev_bytes, prev_ts in recent_payloads:
                            if prev_bytes == data_bytes and (now_m - prev_ts) < 0.5:
                                if hasattr(msg, "ack") and isinstance(reply, str) and reply.startswith("$JS.ACK."):
                                    try:
                                        await msg.ack()
                                    except (NotJSMessageError, MsgAlreadyAckdError) as ack_err:
                                        logger.debug(f"[NATS] Msg already acked or non-JS: {ack_err}")
                                    except Exception as err:
                                        logger.debug(f"[NATS] JetStream ack failed on {getattr(msg, 'subject', subject)}: {err}")
                                logger.warning(
                                    "[NATS] Dropped duplicate JetStream/core payload on %s within 0.5s",
                                    getattr(msg, "subject", subject),
                                )
                                return
                        recent_payloads.append((data_bytes, now_m))
                        await _msg_handler(msg)

                    js_sub = await self.js.subscribe(subject, cb=_dedup_msg_handler, **js_kwargs)
                    if queue:
                        core_sub = await self.nc.subscribe(subject, queue=queue, cb=_dedup_msg_handler)
                    else:
                        core_sub = await self.nc.subscribe(subject, cb=_dedup_msg_handler)
                    self._extra_subs.append(core_sub)
                    return js_sub
                except Exception as e:
                    logger.critical(
                        "[NATS] JetStream subscribe failed on %s: %s. Falling back to core subscribe; durability is degraded.",
                        subject,
                        e,
                    )

            if queue:
                return await self.nc.subscribe(subject, queue=queue, cb=_msg_handler)
            return await self.nc.subscribe(subject, cb=_msg_handler)

        if self.env not in ("test", "backtest"):
            self.is_connected = False
            logger.critical(f"[NATS] Subscribe attempted while not connected in {self.env} on {subject}. Failing closed.")
            raise NatsTransportError(f"NATS not connected in {self.env} while subscribing to {subject}")

        # In-memory registration
        self._in_memory_subs[subject].append(handler)
        if deliver_policy is not None and subject in self._in_memory_retained:
            retained_data = self._in_memory_retained[subject]
            t = asyncio.create_task(handler(retained_data))
            self._bg_tasks.add(t)
            t.add_done_callback(self._on_bg_task_done)
        return handler

    async def ping(self) -> float:
        """Measure round-trip time (latency in ms) to NATS server via PING/PONG."""
        if self.nc and self.nc.is_connected:
            try:
                rtt_s = await self.nc.rtt(timeout=2.0)
                return round(rtt_s * 1000.0, 2)
            except Exception as rtt_err:
                logger.debug(f"[NATS] rtt() failed, falling back to flush(): {rtt_err}")
                try:
                    t0 = asyncio.get_running_loop().time()
                    await self.nc.flush(timeout=2.0)
                    return round((asyncio.get_running_loop().time() - t0) * 1000.0, 2)
                except Exception as flush_err:
                    logger.warning(f"[NATS] flush() ping failed: {flush_err}")
                    return -1.0
        logger.warning("[NATS] ping requested while disconnected")
        return -1.0

    async def close(self) -> None:
        """Gracefully close NATS connection with bounded drain timeout."""
        self._closing = True
        for sub in self._extra_subs:
            try:
                if hasattr(sub, "unsubscribe"):
                    await asyncio.wait_for(sub.unsubscribe(), timeout=1.0)
            except Exception as unsub_err:
                logger.debug(f"[NATS] Extra sub unsubscribe notice: {unsub_err}")
        self._extra_subs.clear()
        if self.nc and not self.nc.is_closed:
            try:
                await asyncio.wait_for(self.nc.drain(), timeout=2.0)
            except TimeoutError:
                logger.warning("[NATS] drain() timed out after 2.0s; forcing close().")
                await self.nc.close()
            except Exception as drain_err:
                logger.warning(f"[NATS] drain() error ({drain_err}); forcing close().")
                if not self.nc.is_closed:
                    await self.nc.close()
            self.is_connected = False
            logger.info("[NATS] Connection closed.")

    async def _on_error(self, e: Exception) -> None:
        if isinstance(e, NotJSMessageError) or "not a jetstream message" in str(e).lower():
            logger.debug(f"[NATS] Suppressed non-JetStream ack error: {e}")
            return
        logger.error(f"[NATS] Internal error: {e}")

    async def _on_disconnected(self) -> None:
        self.is_connected = False
        logger.warning("[NATS] Disconnected from server.")

    async def _on_reconnected(self) -> None:
        self.is_connected = True
        logger.info("[NATS] Reconnected successfully.")
        if self.js is not None:
            t = asyncio.create_task(self._ensure_stream())
            self._bg_tasks.add(t)
            t.add_done_callback(self._on_bg_task_done)

    async def _on_closed(self) -> None:
        self.is_connected = False
        logger.critical("[NATS] Connection permanently closed.")
        if self.env not in ("test", "backtest") and not getattr(self, "_closing", False):
            import os
            os._exit(1)


# Backward-compatibility alias
NatsClient = AsyncNatsBus
