"""KafkaResponder: a rules-driven Kafka consumer-group simulator (ADR-0015).

The Kafka counterpart of :class:`~worker.adapters.nats.responder.NatsResponder`.
It binds no port: it connects out to the team's cluster, joins consumer group
``group_id`` on ``topics``, decodes each record through the codec layer, matches
rules, and answers request/reply traffic by producing to the reply topic named
in the request's headers (Spring Kafka convention by default), copying the
correlation header verbatim and reusing the request key. A record with no
reply topic anywhere is consume-only: counted, matched, not answered.

Same duck-typed surface as the other responders (``start``/``stop``/
``serve_forever``/``port``/``protocol``/``rules``/``received``/``faults``/
``stats``/``peers``/``reset_stats``/``set_chaos``/``global_chaos``/``by_mti``/
``by_rc``) so the saved-simulator registry, Live Sessions and the Simulators
page work unchanged. ``by_mti`` is keyed by **topic**; ``by_rc`` by the reply's
response code.

Config (JSON-friendly)::

    {
      "protocol": "kafka",
      "host": "broker-1", "port": 9092,          # or "bootstrap_servers": [...]
      "topics": ["pay.auth"],                    # or a single "topic"
      "group_id": "payprobe.sim.issuer",         # partitions split across members
      "reply_topic": "pay.auth.reply",           # fallback when a request names none
      "codec": "json",                           # json | bytes | iso8583 | avro
      "schema_registry": {"url": "https://registry:8081"},  # avro only (ADR-0016)
      "rules": [
        {"when": {"topic": "pay.auth", "body": {"amount": {"gte": 1000}},
                  "headers": {"source": "pos"}, "key": {"prefix": "4111"}},
         "respond": {"json": {"decision": "DECLINE"}}}
      ],
      "default": {"json": {"decision": "APPROVE"}}
    }

Offsets (ADR-0015 decision 7): on the **first** assignment after ``start()``
every partition moves to its end, so requests left over from an earlier run are
skipped; later rebalances resume the group's committed offsets.

With the ``avro`` codec (ADR-0016) requests are decoded by the schema id in
their header and a reply is encoded with the reply topic's value subject
(``<reply topic>-value``, or the pin in ``avro.value_subjects``). A reply that
does not fit that schema is not sent: it counts as an error and the requester
times out.

Chaos reuses :mod:`worker.adapters.tcp.chaos` exactly as the NATS responder does.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from ..messaging import codecs
from ..messaging.matching import dig, match_condition
from ..tcp.chaos import ChaosEngine
from . import adapter as _kafka

log = logging.getLogger(__name__)

DEFAULT_GROUP = "payprobe.responder"


def _listener_for(responder: KafkaResponder):
    """An aiokafka rebalance listener bound to ``responder`` (aiokafka checks
    the base class, so it is built lazily with the optional import)."""
    from aiokafka.abc import ConsumerRebalanceListener

    class _Listener(ConsumerRebalanceListener):
        async def on_partitions_revoked(self, revoked):
            responder._assigned -= set(revoked)

        async def on_partitions_assigned(self, assigned):
            await responder._on_assigned(set(assigned))

    return _Listener()


class KafkaResponder:
    PROTOCOL = "kafka"

    def __init__(self, config: dict) -> None:
        self.config = config
        self.protocol = config.get("protocol", self.PROTOCOL)
        self.codec = codecs.check(config.get("codec"), "kafka")
        self._avro = None
        self.rules = config.get("rules", [])
        self.default = config.get("default", {"json": {"status": "ok"}})

        topics = config.get("topics") or config.get("topic") or []
        self.topics: list[str] = [topics] if isinstance(topics, str) else [str(t) for t in topics]
        self.group_id: str = str(config.get("group_id") or DEFAULT_GROUP)
        self.reply_topic: str = str(config.get("reply_topic") or "")
        names = config.get("reply_headers") or {}
        self.correlation_header = str(names.get("correlation") or _kafka.DEFAULT_CORRELATION_HEADER)
        self.reply_topic_header = str(names.get("reply_topic") or _kafka.DEFAULT_REPLY_TOPIC_HEADER)
        self.ready_timeout = float(config.get("ready_timeout_sec", 15))

        self.global_chaos: dict = config.get("chaos") or {}
        self.chaos = ChaosEngine(self.global_chaos.get("seed"))
        self.faults = 0
        self.errors = 0
        self.received: list[dict] = []

        self._consumer = None
        self._producer = None
        self._task: asyncio.Task | None = None
        self._closed = asyncio.Event()
        self._joined = asyncio.Event()
        self._first_assignment = True
        self._assigned: set = set()
        #: records seen per partition, for Live Sessions rows.
        self._per_partition: dict[tuple[str, int], int] = {}

        self.started_at = time.time()
        self.by_mti: dict[str, int] = {}
        self.by_rc: dict[str, int] = {}

    # -- lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        """Connect, join the group and wait (bounded) for the first assignment.
        Binds no port. Does not fail when the join takes longer than
        ``ready_timeout_sec``: ``listening()`` reports the truth."""
        if not self.topics:
            raise ValueError(
                "kafka responder has no topics to consume; set 'topic' or 'topics' "
                "on the connection"
            )
        self._closed = asyncio.Event()
        self._joined = asyncio.Event()
        self._first_assignment = True
        bootstrap = _kafka.bootstrap_from(self.config)
        opts = _kafka.client_opts(self.config)
        self._avro = _kafka.make_avro(self.codec, self.config)
        if self._avro is not None:
            try:  # the fallback reply topic's writer schema now: a missing subject fails start
                await self._avro.prepare([self.reply_topic])
            except Exception:
                await self._close_avro()
                raise
        producer = _kafka._make_producer(
            bootstrap_servers=bootstrap, acks=_kafka._acks(self.config.get("acks")), **opts
        )
        await producer.start()
        self._producer = producer
        consumer = _kafka._make_consumer(
            bootstrap_servers=bootstrap,
            group_id=self.group_id,
            enable_auto_commit=True,
            auto_offset_reset="latest",
            **opts,
        )
        consumer.subscribe(self.topics, listener=_listener_for(self))
        try:
            await consumer.start()
        except Exception:
            await producer.stop()
            self._producer = None
            await self._close_avro()
            raise
        self._consumer = consumer
        self._task = asyncio.create_task(self._loop())
        try:
            await asyncio.wait_for(self._joined.wait(), self.ready_timeout)
        except TimeoutError:
            log.warning(
                "kafka responder %s: no partition assignment within %.0f s",
                self.group_id,
                self.ready_timeout,
            )

    async def _on_assigned(self, assigned: set) -> None:
        if self._first_assignment and assigned and self._consumer is not None:
            await self._consumer.seek_to_end(*assigned)
            self._first_assignment = False
        self._assigned = set(assigned)
        self._joined.set()

    @property
    def port(self) -> None:
        """Kafka binds no port; the uniqueness resource is the topic claim."""
        return None

    def listening(self) -> bool:
        """Port-less liveness: connected and joined to the group. A joined
        member may still hold zero partitions (more members than partitions);
        ``peers()`` shows that."""
        return self._consumer is not None and self._joined.is_set()

    def channels(self) -> list[str]:
        """Broker channel keys this responder serves (ADR-0015 decision 10)."""
        return [f"kafka:{t}" for t in self.topics]

    async def stop(self) -> None:
        self._closed.set()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        # Leave the group (commits, then leaves). The group itself and its
        # offsets stay on the cluster: stop-ownership never touches the broker.
        for attr in ("_consumer", "_producer"):
            client = getattr(self, attr)
            setattr(self, attr, None)
            if client is not None:
                try:
                    await client.stop()
                except Exception as exc:  # noqa: BLE001 - best-effort teardown
                    log.debug("kafka responder: stop error: %s", exc)
        self._assigned = set()
        self._joined.clear()
        await self._close_avro()

    async def _close_avro(self) -> None:
        codec, self._avro = self._avro, None
        if codec is not None:
            await codec.close()

    async def serve_forever(self) -> None:
        await self._closed.wait()

    def set_chaos(self, cfg: dict | None) -> dict:
        cfg = dict(cfg or {})
        if cfg.get("seed") is not None:
            self.chaos = ChaosEngine(cfg.get("seed"))
        self.global_chaos = cfg
        self.config["chaos"] = cfg
        return cfg

    # -- metrics -------------------------------------------------------------

    def reset_stats(self) -> None:
        self.received.clear()
        self.faults = 0
        self.errors = 0
        self.by_mti.clear()
        self.by_rc.clear()
        self._per_partition.clear()
        self.started_at = time.time()

    def peers(self) -> list[dict]:
        """One row per assigned partition (no client holds a socket to us)."""
        now = time.time()
        return [
            {
                "peer": f"{tp.topic}[{tp.partition}]@{self.group_id}",
                "since": round(self.started_at, 3),
                "connected_s": round(now - self.started_at, 1),
                "messages": self._per_partition.get((tp.topic, tp.partition), 0),
                "idle_s": 0.0,
            }
            for tp in sorted(self._assigned, key=lambda t: (t.topic, t.partition))
        ]

    def stats(self) -> dict:
        elapsed = max(1e-6, time.time() - self.started_at)
        total = len(self.received)
        return {
            "received": total,
            "faults": self.faults,
            "errors": self.errors,
            "elapsed_s": round(elapsed, 1),
            "avg_rps": round(total / elapsed, 2),
            "by_mti": dict(self.by_mti),
            "by_response_code": dict(self.by_rc),
            "group_id": self.group_id,
            "partitions": len(self._assigned),
        }

    def _response_code(self, action: dict) -> str:
        if action.get("drop"):
            return "(drop)"
        body = action.get("json", action.get("body"))
        if isinstance(body, dict):
            for k in ("status", "decision", "response_code", "code"):
                if body.get(k) is not None:
                    return str(body[k])
        return "reply"

    # -- consume loop --------------------------------------------------------

    async def _loop(self) -> None:
        consumer = self._consumer
        while not self._closed.is_set():
            try:
                batch = await consumer.getmany(timeout_ms=500)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep consuming; the cluster may recover
                log.warning("kafka responder %s: %s", self.group_id, exc)
                await asyncio.sleep(0.5)
                continue
            for records in batch.values():
                # one partition's records in order; partitions in parallel
                await asyncio.gather(*(self._safe_handle(m) for m in records))

    async def _safe_handle(self, msg: Any) -> None:
        try:
            await self._handle(msg)
        except Exception as exc:  # noqa: BLE001 - one bad record must not stop the group
            self.errors += 1
            log.warning("kafka responder %s: record failed: %s", self.group_id, exc)

    async def _handle(self, msg: Any) -> None:
        parsed = await self._decode(msg)
        self.received.append(parsed)
        topic = str(parsed.get("topic") or "?")
        self.by_mti[topic] = self.by_mti.get(topic, 0) + 1
        part_key = (topic, parsed.get("partition"))
        self._per_partition[part_key] = self._per_partition.get(part_key, 0) + 1

        action = await self._resolve_async(parsed)

        merged = {**self.global_chaos, **(action.get("chaos") or {})}
        outcome = self.chaos.plan(merged)
        if outcome.active:
            self.faults += 1
            parsed["chaos"] = outcome.summary()

        delay = action.get("delay_ms", 0) + outcome.latency_ms
        if delay:
            await asyncio.sleep(delay / 1000)

        if action.get("drop") or outcome.drop:
            self.by_rc["(drop)"] = self.by_rc.get("(drop)", 0) + 1
            return  # answer nothing; the requester times out
        code = self._response_code(action)
        self.by_rc[code] = self.by_rc.get(code, 0) + 1

        reply_to = parsed.get("reply_topic") or action.get("topic") or self.reply_topic
        if not reply_to:
            return  # consume-only record

        body_obj = action.get("json", action.get("body", {}))
        if self._avro is not None:
            data = await self._avro.encode(body_obj, str(reply_to))
        else:
            data = codecs.encode(body_obj, self.codec, self.config)
        if outcome.malformed and self.codec != "iso8583":
            data = (data or b"{}")[:-1] + b',"<<malformed>>' if len(data) > 1 else b"{"
        if outcome.partial:
            data = data[: max(1, len(data) // 2)]
        headers = [
            (str(k), _kafka.to_bytes(v) or b"") for k, v in (action.get("headers") or {}).items()
        ]
        if parsed.get("correlation") is not None:
            headers.append((self.correlation_header, parsed["correlation"]))
        await self._producer.send_and_wait(
            str(reply_to), data, key=parsed.get("raw_key"), headers=headers or None
        )

    async def _decode(self, msg: Any) -> dict:
        """An inbound record as the dict rules match on: ``topic``, ``key``,
        ``headers``, ``body`` (plus ``schema_id`` for Avro) and the reply
        routing fields."""
        view = await _kafka.decode_view(msg, self.codec, self.config, self._avro)
        raw_headers = getattr(msg, "headers", None)
        reply = _kafka.header_value(raw_headers, self.reply_topic_header)
        view.update(
            {
                "raw": getattr(msg, "value", b"") or b"",
                "raw_key": getattr(msg, "key", None),
                "correlation": _kafka.header_value(raw_headers, self.correlation_header),
                "reply_topic": _kafka.text_of(reply) if reply else "",
            }
        )
        return view

    # -- rule resolution -----------------------------------------------------

    async def _resolve_async(self, parsed: dict) -> dict:
        """Async hook (the flow responder overrides it to walk a graph)."""
        return self._resolve(parsed)

    def _resolve(self, parsed: dict) -> dict:
        for rule in self.rules:
            if self._matches(rule.get("when", {}), parsed):
                return rule.get("respond", {})
        return dict(self.default)

    def _matches(self, when: dict, parsed: dict) -> bool:
        if "topic" in when and not match_condition(parsed.get("topic", ""), when["topic"]):
            return False
        if "key" in when and not match_condition(parsed.get("key"), when["key"]):
            return False
        headers = parsed.get("headers") or {}
        for name, cond in (when.get("headers") or {}).items():
            if not match_condition(headers.get(name), cond):
                return False
        body = parsed.get("body")
        for path, cond in (when.get("body") or {}).items():
            if not match_condition(dig(body, path), cond):
                return False
        return True
