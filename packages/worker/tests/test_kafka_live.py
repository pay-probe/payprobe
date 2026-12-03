"""Kafka family against a real broker (ADR-0015). Opt-in: set
``KAFKA_TEST_BOOTSTRAP`` (for example ``localhost:19092``); skipped otherwise.

Every test creates its own uniquely named topics through the adapter's
``create_topics`` with ``delete_on_stop``, so a run leaves nothing behind.

A standalone single-node broker for this suite::

    docker run -d --rm --name pp-kafka-test -p 127.0.0.1:19092:19092 \\
      -e KAFKA_NODE_ID=1 -e KAFKA_PROCESS_ROLES=broker,controller \\
      -e KAFKA_LISTENERS=PLAINTEXT://:19092,CONTROLLER://:29093 \\
      -e KAFKA_ADVERTISED_LISTENERS=PLAINTEXT://localhost:19092 \\
      -e KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER \\
      -e KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT \\
      -e KAFKA_CONTROLLER_QUORUM_VOTERS=1@localhost:29093 \\
      -e KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1 \\
      -e KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0 apache/kafka:4.3.2
"""

import asyncio
import json
import os
import uuid

import pytest

pytest.importorskip("aiokafka")

BOOTSTRAP = os.environ.get("KAFKA_TEST_BOOTSTRAP")
pytestmark = pytest.mark.skipif(not BOOTSTRAP, reason="set KAFKA_TEST_BOOTSTRAP for live Kafka")

from worker.adapters.kafka.adapter import KafkaAdapter


def _names():
    tag = uuid.uuid4().hex[:8]
    return f"pp.test.{tag}.req", f"pp.test.{tag}.rep"


def _client_cfg(req, rep, **extra):
    return {
        "adapter": "kafka",
        "bootstrap_servers": [BOOTSTRAP],
        "topic": req,
        "reply_topic": rep,
        "request_timeout_sec": 10,
        "create_topics": {"partitions": 3, "replication_factor": 1},
        "delete_on_stop": True,
        **extra,
    }


async def _echo(req: str, stop: asyncio.Event):
    """A plain aiokafka service: answer each request on its reply-topic header."""
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

    consumer = AIOKafkaConsumer(
        req,
        bootstrap_servers=BOOTSTRAP,
        group_id=f"pp.test.echo.{req}",
        auto_offset_reset="earliest",
    )
    producer = AIOKafkaProducer(bootstrap_servers=BOOTSTRAP)
    await consumer.start()
    await producer.start()
    try:
        while not stop.is_set():
            batch = await consumer.getmany(timeout_ms=200)
            for records in batch.values():
                for m in records:
                    h = dict(m.headers)
                    if "kafka_replyTopic" not in h:
                        continue  # a plain produce, nothing to answer
                    body = {"decision": "APPROVE", "echo": json.loads(m.value)}
                    await producer.send_and_wait(
                        h["kafka_replyTopic"].decode(),
                        json.dumps(body).encode(),
                        key=m.key,
                        headers=[("kafka_correlationId", h["kafka_correlationId"])],
                    )
    finally:
        await consumer.stop()
        await producer.stop()


async def test_live_produce_request_consume_and_cleanup():
    req, rep = _names()
    a = KafkaAdapter(_client_cfg(req, rep))
    await a.connect()
    stop = asyncio.Event()
    svc = asyncio.create_task(_echo(req, stop))
    try:
        assert await a.health_check()
        produced = await a.execute("produce", {"key": "k0", "body": {"warmup": True}})
        assert produced.success, produced.error
        assert produced.response_payload["offset"] >= 0

        results = await asyncio.gather(
            *[a.execute("request", {"key": f"k{i}", "body": {"i": i}}) for i in range(10)]
        )
        assert all(r.success for r in results), [r.error for r in results if not r.success]
        assert sorted(r.response_payload["data"]["echo"]["i"] for r in results) == list(range(10))

        seen = await a.execute(
            "consume", {"topic": req, "match": {"body.i": 7, "key": "k7"}, "timeout": 5}
        )
        assert seen.success, seen.error
        assert seen.response_payload["body"] == {"i": 7}
    finally:
        stop.set()
        try:
            await svc
        finally:
            await a.disconnect()

    from aiokafka.admin import AIOKafkaAdminClient

    admin = AIOKafkaAdminClient(bootstrap_servers=BOOTSTRAP)
    await admin.start()
    try:
        remaining = set(await admin.list_topics())
    finally:
        await admin.close()
    assert req not in remaining and rep not in remaining


async def test_live_adapter_round_trips_through_the_responder():
    from worker.adapters.kafka.responder import KafkaResponder

    req, rep = _names()
    a = KafkaAdapter(_client_cfg(req, rep))
    await a.connect()  # creates both topics (3 partitions each)
    r = KafkaResponder(
        {
            "protocol": "kafka",
            "bootstrap_servers": [BOOTSTRAP],
            "topics": [req],
            "group_id": f"pp.test.resp.{req}",
            "rules": [
                {
                    "when": {"body": {"amount": {"gte": 1000}}},
                    "respond": {"json": {"decision": "DECLINE"}},
                }
            ],
            "default": {"json": {"decision": "APPROVE"}},
            "ready_timeout_sec": 15,
        }
    )
    await r.start()
    try:
        deadline = asyncio.get_running_loop().time() + 15
        while len(r._assigned) < 3:  # first assignment seeks to end: wait for it
            assert asyncio.get_running_loop().time() < deadline, "no partition assignment"
            await asyncio.sleep(0.1)
        results = await asyncio.gather(
            *[a.execute("request", {"key": f"k{i}", "body": {"amount": i * 300}}) for i in range(8)]
        )
        assert all(x.success for x in results), [x.error for x in results if not x.success]
        decisions = [x.response_payload["data"]["decision"] for x in results]
        assert decisions == ["APPROVE"] * 4 + ["DECLINE"] * 4
        assert r.stats()["received"] == 8
    finally:
        await r.stop()
        await a.disconnect()
