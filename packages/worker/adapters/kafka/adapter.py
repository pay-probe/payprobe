"""KafkaAdapter: the outbound Apache Kafka client connection (ADR-0015).

Like NATS (ADR-0006), Kafka is broker-mediated: the adapter connects *out* to
the cluster and meets its peers on topics. It is a reusable connection (a
bootstrap address plus a default topic and codec) callable by name from
scenarios, participant flows, groups and load runs, and overridable per
environment.

Config (worker-shaped, e.g. an environment ``adapters`` entry)::

    {
      "adapter": "kafka",
      "host": "broker-1", "port": 9092,          # one bootstrap broker (invariant #7)
      "bootstrap_servers": ["broker-1:9092",     # ...or an explicit list
                            "broker-2:9092"],
      "topic": "pay.auth",                       # default topic
      "reply_topic": "pay.auth.reply",           # where `request` waits
      "codec": "json",                           # json | bytes | iso8583 | avro
      "schema_registry": {"url": "https://registry:8081",   # avro only (ADR-0016)
                          "auth": {"username": "...", "password": "..."}},
      "avro": {"value_subjects": {"pay.auth": "auth-v2"}},  # optional pins
      "acks": "all",                             # all | 1 | 0
      "request_timeout_sec": 2.0,
      "headers": {"source": "payprobe"},         # static headers on every produce
      "reply_headers": {"correlation": "kafka_correlationId",
                        "reply_topic": "kafka_replyTopic"},
      "create_topics": {"partitions": 3, "replication_factor": 3,
                        "retention_ms": 3600000},  # create topic / reply_topic if missing
      "delete_on_stop": false,
      "security_protocol": "SASL_SSL", "sasl_mechanism": "SCRAM-SHA-512",
      "auth": {"username": "...", "password": "..."},
      "tls": {"ca_pem": "-----BEGIN CERTIFICATE-----..."}
    }

Actions:

* ``produce`` (alias ``publish``; any unknown verb): send one message and
  await the broker ack. Returns topic / partition / offset / timestamp.
* ``request``: produce with a correlation id and the reply topic in headers
  (Spring Kafka's ``kafka_correlationId`` / ``kafka_replyTopic`` by default),
  then wait for the reply that carries the same correlation bytes.
* ``consume``: wait for the first message on a topic that satisfies ``match``
  (the responder rule vocabulary), reading from a point just before the
  call, so an event the previous step caused is found.

Reply routing (ADR-0015 decision 6): each adapter instance owns one reply
consumer with **no consumer group**, assigned every partition of the reply
topic and positioned at the end inside :meth:`connect`, so it is ready before
the first produce and leaves nothing on the broker. Every instance reads every
reply and keeps only its own; that is the price of never losing a reply to a
sibling instance (load workers share a connection).

``aiokafka`` is imported only inside the factory functions below, so a missing
dependency means "adapter unavailable" and tests can substitute fakes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import ssl
import time
import uuid
from collections import OrderedDict
from typing import Any

from payprobe_common.security_scope import guard_unscoped

from ..base.base_adapter import BaseAdapter, StepResult
from ..messaging import avro, codecs
from ..messaging.matching import dig, match_condition

log = logging.getLogger(__name__)

DEFAULT_PORT = 9092
DEFAULT_CORRELATION_HEADER = "kafka_correlationId"
DEFAULT_REPLY_TOPIC_HEADER = "kafka_replyTopic"
#: retention PayProbe puts on a topic it creates when the spec names none, so a
#: load test cannot fill a broker's disk (ADR-0015 decision 9): 1 h.
DEFAULT_RETENTION_MS = 3_600_000
#: ``consume`` reads from max(connect, now - lookback) - skew by default.
CONSUME_LOOKBACK_MS = 30_000
CONSUME_SKEW_MS = 2_000
#: correlation ids this instance gave up on, remembered to count late replies.
_TIMED_OUT_MEMORY = 10_000


# -- aiokafka factories (lazy import; tests monkeypatch these) -----------------


def _make_producer(**kwargs: Any):
    from aiokafka import AIOKafkaProducer

    guard_unscoped(kwargs.get("bootstrap_servers"), what="a Kafka producer")
    return AIOKafkaProducer(**kwargs)


def _make_consumer(*topics: str, **kwargs: Any):
    from aiokafka import AIOKafkaConsumer

    guard_unscoped(kwargs.get("bootstrap_servers"), what="a Kafka consumer")
    return AIOKafkaConsumer(*topics, **kwargs)


def _make_admin(**kwargs: Any):
    from aiokafka.admin import AIOKafkaAdminClient

    guard_unscoped(kwargs.get("bootstrap_servers"), what="a Kafka admin client")
    return AIOKafkaAdminClient(**kwargs)


def _topic_partition(topic: str, partition: int):
    from aiokafka import TopicPartition

    return TopicPartition(topic, partition)


def _new_topic(name: str, partitions: int, replication: int, configs: dict):
    from aiokafka.admin import NewTopic

    return NewTopic(name, partitions, replication, topic_configs=configs)


async def _topic_partitions(consumer: Any, topic: str) -> list[int]:
    """Partition ids of ``topic``, fetched from the cluster. A consumer only
    tracks metadata for what it subscribed to, so ask for all metadata once
    (``partitions_for_topic`` alone answers None for an unassigned topic)."""
    cluster = await consumer._client.fetch_all_metadata()
    parts = cluster.partitions_for_topic(topic)
    if not parts:
        raise ValueError(f"kafka topic '{topic}' does not exist on the cluster")
    return sorted(parts)


# -- config helpers (shared with the responder and the orchestrator) ----------


def bootstrap_from(config: dict) -> list[str]:
    """The bootstrap broker list. An explicit ``bootstrap_servers`` wins;
    otherwise one ``host:port`` from the single-port connection model."""
    servers = config.get("bootstrap_servers")
    if servers:
        items = servers if isinstance(servers, list) else str(servers).split(",")
        return [str(s).strip() for s in items if str(s).strip()]
    host = str(config.get("host") or "127.0.0.1")
    port = int(config.get("port") or DEFAULT_PORT)
    return [f"{host}:{port}"]


def client_opts(config: dict) -> dict:
    """aiokafka keyword arguments for security and timeouts. Credentials ride
    the connection like every other secret (encrypted at rest, masked on read:
    invariant #8); here they are already decrypted. TLS always verifies: the
    system trust store plus an optional ``tls.ca_pem``; there is no skip."""
    opts: dict[str, Any] = {}
    proto = str(config.get("security_protocol") or "PLAINTEXT").upper()
    opts["security_protocol"] = proto
    if proto in ("SSL", "SASL_SSL"):
        ctx = ssl.create_default_context()
        ca_pem = (config.get("tls") or {}).get("ca_pem")
        if ca_pem:
            ctx.load_verify_locations(cadata=str(ca_pem))
        opts["ssl_context"] = ctx
    if proto.startswith("SASL"):
        auth = config.get("auth") or {}
        opts["sasl_mechanism"] = str(config.get("sasl_mechanism") or "PLAIN").upper()
        opts["sasl_plain_username"] = str(auth.get("username") or "")
        opts["sasl_plain_password"] = str(auth.get("password") or "")
    timeout_ms = int(float(config.get("connect_timeout_sec", 10)) * 1000)
    opts["request_timeout_ms"] = max(timeout_ms, 1000)
    if config.get("name"):
        opts["client_id"] = f"payprobe-{config['name']}"
    return opts


def _acks(value: Any) -> Any:
    v = str(value if value is not None else "all").lower()
    if v in ("all", "-1"):
        return "all"
    return 0 if v == "0" else 1


def to_bytes(value: Any) -> bytes | None:
    """Key / header value as bytes: bytes as is, str as UTF-8, anything else as
    JSON. None stays None (no key)."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    return json.dumps(value).encode("utf-8")


def text_of(raw: bytes | None) -> str | None:
    return None if raw is None else bytes(raw).decode("utf-8", errors="replace")


def headers_dict(headers: Any) -> dict[str, str]:
    """aiokafka headers (a sequence of ``(name, bytes)``) as a readable dict.
    A repeated header keeps its first value."""
    out: dict[str, str] = {}
    for name, value in headers or ():
        out.setdefault(str(name), text_of(value) or "")
    return out


def header_value(headers: Any, name: str) -> bytes | None:
    for hname, value in headers or ():
        if hname == name:
            return bytes(value) if value is not None else None
    return None


def _envelope(msg: Any) -> dict:
    return {
        "topic": getattr(msg, "topic", None),
        "partition": getattr(msg, "partition", None),
        "offset": getattr(msg, "offset", None),
        "timestamp": getattr(msg, "timestamp", None),
        "key": text_of(getattr(msg, "key", None)),
        "headers": headers_dict(getattr(msg, "headers", None)),
    }


def message_view(msg: Any, codec: str, config: dict) -> dict:
    """One consumed record as the dict rules and ``match`` look at."""
    return {
        **_envelope(msg),
        "body": codecs.decode(getattr(msg, "value", b"") or b"", codec, config),
    }


async def decode_view(
    msg: Any, codec: str, config: dict, avro_codec: avro.AvroCodec | None
) -> dict:
    """``message_view`` for every codec: Avro decodes through the instance's
    registry cache and adds ``schema_id``; never raises (ADR-0016 decision 8)."""
    if avro_codec is None:
        return message_view(msg, codec, config)
    body, schema_id = await avro_codec.decode(getattr(msg, "value", b"") or b"")
    return {**_envelope(msg), "body": body, "schema_id": schema_id}


def make_avro(codec: str, config: dict) -> avro.AvroCodec | None:
    """The per-instance Avro codec when ``codec`` is ``avro``, else None."""
    return avro.AvroCodec(config) if codec == "avro" else None


def matches(match: dict, view: dict) -> bool:
    """Every ``path: condition`` in ``match`` holds on ``view``."""
    return all(match_condition(dig(view, path), cond) for path, cond in (match or {}).items())


class KafkaAdapter(BaseAdapter):
    #: Payload keys that steer *how* a message is sent, never part of its body.
    _CONTROL_KEYS = ("topic", "key", "headers", "partition", "timeout", "match", "since_ms")

    async def connect(self) -> None:
        cfg = self.config
        self.bootstrap = bootstrap_from(cfg)
        self.topic = str(cfg.get("topic") or "")
        self.reply_topic = str(cfg.get("reply_topic") or "")
        self.codec = codecs.check(cfg.get("codec"), "kafka")
        self.request_timeout = float(cfg.get("request_timeout_sec", 2.0))
        names = cfg.get("reply_headers") or {}
        self.correlation_header = str(names.get("correlation") or DEFAULT_CORRELATION_HEADER)
        self.reply_topic_header = str(names.get("reply_topic") or DEFAULT_REPLY_TOPIC_HEADER)
        self._opts = client_opts(cfg)
        self._connected_ms = int(time.time() * 1000)
        self._pending: dict[bytes, asyncio.Future] = {}
        self._timed_out: OrderedDict[bytes, None] = OrderedDict()
        self._late = 0
        self._reply_task: asyncio.Task | None = None
        self._reply_consumer = None
        #: stop-ownership (invariant #5): topics THIS connection created.
        self._created_topics: list[str] = []
        self._avro = make_avro(self.codec, cfg)
        if self._avro is not None:
            try:  # the default topic's writer schema now: a missing subject fails the connect
                await self._avro.prepare([self.topic])
            except Exception:
                await self.disconnect()
                raise
        if cfg.get("create_topics"):
            await self.ensure_topics()
        producer = _make_producer(
            bootstrap_servers=self.bootstrap, acks=_acks(cfg.get("acks")), **self._opts
        )
        await producer.start()
        self._producer = producer
        if self.reply_topic:
            try:
                await self._start_reply_consumer()
            except Exception:
                await self.disconnect()
                raise

    # -- topics -------------------------------------------------------------

    async def ensure_topics(self) -> dict:
        """Create ``topic`` and ``reply_topic`` when missing, per the
        connection's ``create_topics`` spec. A topic found on the broker is
        left exactly as found and is not ours to delete. Idempotent: many load
        workers may race here; a topic another worker created first is not
        ours either."""
        spec = dict(self.config.get("create_topics") or {})
        names = [n for n in dict.fromkeys([self.topic, self.reply_topic]) if n]
        if not names:
            return {"created": []}
        admin = _make_admin(bootstrap_servers=self.bootstrap, **self._opts)
        await admin.start()
        try:
            existing = set(await admin.list_topics())
            wanted = [n for n in names if n not in existing]
            if not wanted:
                return {"created": []}
            replication = spec.get("replication_factor")
            if replication is None:
                cluster = await admin.describe_cluster()
                replication = min(3, max(1, len(cluster.get("brokers") or [])))
            configs = {"retention.ms": str(int(spec.get("retention_ms") or DEFAULT_RETENTION_MS))}
            if spec.get("retention_bytes") is not None:
                configs["retention.bytes"] = str(int(spec["retention_bytes"]))
            new = [
                _new_topic(n, int(spec.get("partitions") or 3), int(replication), configs)
                for n in wanted
            ]
            resp = await admin.create_topics(new)
            created: list[str] = []
            for err in getattr(resp, "topic_errors", None) or ():
                name, code = err[0], err[1]
                if code == 0:
                    created.append(name)
                elif code != 36:  # 36 = TOPIC_ALREADY_EXISTS: another worker won the race
                    raise RuntimeError(f"kafka create topic '{name}' failed: {err[2] or code}")
            self._created_topics.extend(created)
            return {"created": created}
        finally:
            await admin.close()

    async def _teardown_topics(self) -> None:
        """Delete only topics this connection created, and only when
        ``delete_on_stop`` opts in: topics are shared infrastructure."""
        if not (self._created_topics and self.config.get("delete_on_stop")):
            return
        admin = _make_admin(bootstrap_servers=self.bootstrap, **self._opts)
        try:
            await admin.start()
            await admin.delete_topics(list(self._created_topics))
            self._created_topics = []
        except Exception as exc:  # noqa: BLE001 - teardown is best effort
            log.warning("kafka: could not delete created topics %s: %s", self._created_topics, exc)
        finally:
            with contextlib.suppress(Exception):
                await admin.close()

    # -- reply consumer -------------------------------------------------------

    async def _start_reply_consumer(self) -> None:
        consumer = _make_consumer(
            bootstrap_servers=self.bootstrap,
            group_id=None,
            enable_auto_commit=False,
            auto_offset_reset="latest",
            **self._opts,
        )
        await consumer.start()
        self._reply_consumer = consumer
        parts = await _topic_partitions(consumer, self.reply_topic)
        tps = [_topic_partition(self.reply_topic, p) for p in parts]
        consumer.assign(tps)
        await consumer.seek_to_end(*tps)
        for tp in tps:  # resolve the lazy seek now, before any request is produced
            await consumer.position(tp)
        self._reply_task = asyncio.create_task(self._reply_loop(consumer))

    async def _reply_loop(self, consumer: Any) -> None:
        while True:
            try:
                batch = await consumer.getmany(timeout_ms=500)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep serving; the broker may come back
                log.warning("kafka reply consumer on %s: %s", self.reply_topic, exc)
                await asyncio.sleep(0.5)
                continue
            for records in batch.values():
                for msg in records:
                    self._route_reply(msg)

    async def _view(self, msg: Any) -> dict:
        return await decode_view(msg, self.codec, self.config, getattr(self, "_avro", None))

    async def _encode(self, act: str, payload: dict) -> bytes:
        body = self._body_of(payload)
        if getattr(self, "_avro", None) is not None:
            return await self._avro.encode(body, self._topic_for(act, payload))
        return codecs.encode(body, self.codec, self.config)

    def _route_reply(self, msg: Any) -> None:
        cid = header_value(getattr(msg, "headers", None), self.correlation_header)
        if cid is None:
            return
        fut = self._pending.pop(cid, None)
        if fut is not None:
            if not fut.done():
                fut.set_result(msg)
            return
        if cid in self._timed_out:
            del self._timed_out[cid]
            self._late += 1
        # anything else is another instance's reply: ignore it

    def late_replies(self) -> int:
        return getattr(self, "_late", 0)

    # -- execute -------------------------------------------------------------

    def _topic_for(self, action: str, payload: dict) -> str:
        topic = (payload or {}).get("topic") or self.topic
        if not topic:
            raise ValueError(
                f"kafka {action}: no topic; set one on the connection or in the payload ('topic')"
            )
        return str(topic)

    def _body_of(self, payload: Any) -> Any:
        if not isinstance(payload, dict):
            return payload
        if "body" in payload and set(payload) <= {"body", *self._CONTROL_KEYS}:
            return payload["body"]
        return {k: v for k, v in payload.items() if k not in self._CONTROL_KEYS}

    def _headers_for(self, payload: dict) -> list[tuple[str, bytes]]:
        merged = {**(self.config.get("headers") or {}), **((payload or {}).get("headers") or {})}
        return [(str(k), to_bytes(v) or b"") for k, v in merged.items()]

    async def execute(self, action: str, payload: dict) -> StepResult:
        act = (action or "produce").lower()
        payload = payload or {}
        start = time.monotonic()
        try:
            if act == "consume":
                resp = await self._do_consume(payload)
            else:
                data = await self._encode(act, payload)
                if act == "request":
                    resp = await self._do_request(payload, data)
                else:  # produce / publish / any unknown verb
                    act = "produce" if act != "publish" else act
                    resp = await self._do_produce(payload, data, self._headers_for(payload))
        except Exception as exc:  # noqa: BLE001 - every failure becomes a StepResult
            return StepResult(
                success=False,
                request_payload={"action": act, "payload": payload},
                response_payload={},
                duration_ms=int((time.monotonic() - start) * 1000),
                error=f"{type(exc).__name__}: {exc}",
            )
        return StepResult(
            success=True,
            request_payload={"action": act, "topic": resp.get("topic"), "payload": payload},
            response_payload=resp,
            duration_ms=int((time.monotonic() - start) * 1000),
        )

    async def _do_produce(self, payload: dict, data: bytes, headers: list) -> dict:
        topic = self._topic_for("produce", payload)
        partition = payload.get("partition")
        md = await self._producer.send_and_wait(
            topic,
            data,
            key=to_bytes(payload.get("key")),
            headers=headers or None,
            partition=int(partition) if partition is not None else None,
        )
        return {
            "topic": topic,
            "partition": getattr(md, "partition", None),
            "offset": getattr(md, "offset", None),
            "timestamp": getattr(md, "timestamp", None),
            "bytes": len(data),
            **({"schema_id": avro.header_id(data)} if self.codec == "avro" else {}),
        }

    async def _do_request(self, payload: dict, data: bytes) -> dict:
        if not self.reply_topic or self._reply_consumer is None:
            raise ValueError("kafka request: the connection has no reply_topic to wait on")
        timeout = float(payload.get("timeout") or self.request_timeout)
        cid = uuid.uuid4().hex.encode("ascii")
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[cid] = fut  # registered before produce: a fast reply cannot be missed
        headers = self._headers_for(payload)
        headers += [
            (self.correlation_header, cid),
            (self.reply_topic_header, self.reply_topic.encode("utf-8")),
        ]
        try:
            sent = await self._do_produce(payload, data, headers)
            msg = await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            self._remember_timed_out(cid)
            raise TimeoutError(f"no reply within {timeout:g} s on {self.reply_topic}") from None
        finally:
            self._pending.pop(cid, None)
        view = await self._view(msg)
        return {
            **sent,
            "correlation_id": cid.decode("ascii"),
            "reply_topic": view["topic"],
            "reply_partition": view["partition"],
            "reply_offset": view["offset"],
            "reply_key": view["key"],
            "reply_headers": view["headers"],
            **({"reply_schema_id": view["schema_id"]} if "schema_id" in view else {}),
            "data": view["body"],
        }

    def _remember_timed_out(self, cid: bytes) -> None:
        self._timed_out[cid] = None
        while len(self._timed_out) > _TIMED_OUT_MEMORY:
            self._timed_out.popitem(last=False)

    async def _do_consume(self, payload: dict) -> dict:
        topic = self._topic_for("consume", payload)
        timeout = float(payload.get("timeout") or self.request_timeout)
        match = payload.get("match") or {}
        now_ms = int(time.time() * 1000)
        since = payload.get("since_ms")
        if since is None:
            since = max(self._connected_ms, now_ms - CONSUME_LOOKBACK_MS) - CONSUME_SKEW_MS
        consumer = _make_consumer(
            bootstrap_servers=self.bootstrap,
            group_id=None,
            enable_auto_commit=False,
            auto_offset_reset="latest",
            **self._opts,
        )
        await consumer.start()
        scanned = 0
        try:
            tps = [_topic_partition(topic, p) for p in await _topic_partitions(consumer, topic)]
            consumer.assign(tps)
            found = await consumer.offsets_for_times({tp: int(since) for tp in tps})
            for tp in tps:
                at = found.get(tp)
                if at is None:  # nothing at or after `since` on this partition yet
                    await consumer.seek_to_end(tp)
                else:
                    consumer.seek(tp, at.offset)
            deadline = time.monotonic() + timeout
            while (left := deadline - time.monotonic()) > 0:
                batch = await consumer.getmany(timeout_ms=int(min(left, 0.5) * 1000))
                for records in batch.values():
                    for msg in records:
                        scanned += 1
                        view = await self._view(msg)
                        if matches(match, view):
                            return {**view, "scanned": scanned, "data": view["body"]}
        finally:
            with contextlib.suppress(Exception):
                await consumer.stop()
        raise TimeoutError(
            f"no matching message within {timeout:g} s on {topic} ({scanned} scanned)"
        )

    # -- lifecycle -----------------------------------------------------------

    async def health_check(self) -> bool:
        """Reachability: connect if needed, then read cluster metadata (and the
        default topic's partitions when one is set). Never raises."""
        try:
            if getattr(self, "_producer", None) is None:
                await self.connect()
            if self.topic:
                return bool(await self._producer.partitions_for(self.topic))
            await self._producer.client.fetch_all_metadata()
            return True
        except Exception:  # noqa: BLE001
            return False

    async def disconnect(self) -> None:
        task = getattr(self, "_reply_task", None)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            self._reply_task = None
        for fut in getattr(self, "_pending", {}).values():
            if not fut.done():
                fut.set_exception(ConnectionError("kafka connection closed"))
        self._pending = {}
        for attr in ("_reply_consumer", "_producer"):
            client = getattr(self, attr, None)
            if client is not None:
                with contextlib.suppress(Exception):
                    await client.stop()
                setattr(self, attr, None)
        if getattr(self, "_created_topics", None):
            await self._teardown_topics()
        codec, self._avro = getattr(self, "_avro", None), None
        if codec is not None:
            await codec.close()
