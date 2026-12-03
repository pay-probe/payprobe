"""KafkaAdapter (ADR-0015) against an in-memory cluster (``kafka_fakes``).

What these prove: produce strips control keys and returns the broker position;
request routes each reply to the instance that sent it (two instances on one
connection never steal replies), counts replies that arrive after a timeout,
and is ready before the first produce; consume finds an event produced just
before the call and honours ``match``; topic creation is ownership-tracked and
deletes only what the connection created, only on opt-in; SASL/TLS options map
to aiokafka arguments with verification on.

The real-broker round trip is ``test_kafka_live.py`` (opt-in).
"""

import asyncio
import json

import pytest

pytest.importorskip("aiokafka")  # optional dep (ADR-0015): absent = skip, not fail

import worker.adapters.kafka.adapter as kafka_adapter
from worker.adapters.kafka.adapter import KafkaAdapter, bootstrap_from, client_opts
from worker.tests.kafka_fakes import FakeCluster


@pytest.fixture
def cluster(monkeypatch):
    c = FakeCluster()
    c.add_topic("pay.auth", 3)
    c.add_topic("pay.auth.reply", 3)
    c.install(monkeypatch, kafka_adapter)
    return c


def _cfg(**extra):
    return {
        "adapter": "kafka",
        "host": "broker",
        "port": 9092,
        "topic": "pay.auth",
        "reply_topic": "pay.auth.reply",
        "request_timeout_sec": 0.5,
        **extra,
    }


async def _connected(**extra) -> KafkaAdapter:
    a = KafkaAdapter(_cfg(**extra))
    await a.connect()
    return a


def _echo_responder(cluster, *, delay=0.0, mutate=None):
    """A fake service: answer every request on pay.auth by producing to its
    reply-topic header with the correlation header copied verbatim."""
    seen = {"n": 0}

    async def run():
        while True:
            recs = cluster.records("pay.auth")
            for rec in recs[seen["n"] :]:
                seen["n"] += 1
                hdr = dict(rec.headers)
                body = json.loads(rec.value)
                reply = {"decision": "APPROVE", "echo": body}
                if mutate:
                    reply = mutate(reply)
                if delay:
                    await asyncio.sleep(delay)
                cluster.append(
                    hdr["kafka_replyTopic"].decode(),
                    json.dumps(reply).encode(),
                    key=rec.key,
                    headers=[("kafka_correlationId", hdr["kafka_correlationId"])],
                )
            await asyncio.sleep(0.005)

    return asyncio.create_task(run())


# -- config ----------------------------------------------------------------


def test_bootstrap_from_host_port_and_list():
    assert bootstrap_from({"host": "k1", "port": 19092}) == ["k1:19092"]
    assert bootstrap_from({}) == ["127.0.0.1:9092"]
    assert bootstrap_from({"bootstrap_servers": ["a:1", "b:2"], "host": "x"}) == ["a:1", "b:2"]
    assert bootstrap_from({"bootstrap_servers": "a:1, b:2"}) == ["a:1", "b:2"]


def test_client_opts_sasl_ssl_verifies_tls():
    opts = client_opts(
        {
            "security_protocol": "sasl_ssl",
            "sasl_mechanism": "scram-sha-512",
            "auth": {"username": "u", "password": "p"},
        }
    )
    assert opts["security_protocol"] == "SASL_SSL"
    assert opts["sasl_mechanism"] == "SCRAM-SHA-512"
    assert (opts["sasl_plain_username"], opts["sasl_plain_password"]) == ("u", "p")
    ctx = opts["ssl_context"]
    assert ctx.check_hostname is True
    assert ctx.verify_mode.name == "CERT_REQUIRED"


def test_client_opts_plaintext_has_no_tls_or_sasl():
    opts = client_opts({})
    assert opts["security_protocol"] == "PLAINTEXT"
    assert "ssl_context" not in opts and "sasl_mechanism" not in opts


def test_registry_knows_kafka():
    from worker.adapters.registry import ADAPTER_MAP

    assert ADAPTER_MAP["kafka"] is KafkaAdapter


# -- produce -----------------------------------------------------------------


async def test_produce_strips_control_keys_and_returns_position(cluster):
    a = await _connected(headers={"source": "payprobe"})
    sr = await a.execute(
        "produce",
        {
            "topic": "pay.auth",
            "key": "card-1",
            "headers": {"trace": "t1"},
            "body": {"amount": 1000},
        },
    )
    assert sr.success, sr.error
    rec = cluster.records("pay.auth")[0]
    assert json.loads(rec.value) == {"amount": 1000}
    assert rec.key == b"card-1"
    assert dict(rec.headers) == {"source": b"payprobe", "trace": b"t1"}
    assert sr.response_payload["offset"] == 0
    assert sr.response_payload["partition"] == rec.partition
    await a.disconnect()


async def test_unknown_verb_is_produce_and_flat_payload_is_body(cluster):
    a = await _connected()
    sr = await a.execute("send_auth", {"amount": 5, "timeout": 3})
    assert sr.success
    assert json.loads(cluster.records("pay.auth")[0].value) == {"amount": 5}
    await a.disconnect()


async def test_produce_without_topic_fails_clearly(cluster):
    a = KafkaAdapter(_cfg(topic="", reply_topic=""))
    await a.connect()
    sr = await a.execute("produce", {"body": {}})
    assert not sr.success and "no topic" in sr.error
    await a.disconnect()


# -- request / reply ---------------------------------------------------------


async def test_request_gets_its_reply(cluster):
    a = await _connected()
    svc = _echo_responder(cluster)
    try:
        sr = await a.execute("request", {"key": "c1", "body": {"amount": 1000}})
    finally:
        svc.cancel()
    assert sr.success, sr.error
    resp = sr.response_payload
    assert resp["data"] == {"decision": "APPROVE", "echo": {"amount": 1000}}
    assert resp["reply_topic"] == "pay.auth.reply"
    assert resp["reply_headers"]["kafka_correlationId"] == resp["correlation_id"]
    req = cluster.records("pay.auth")[0]
    assert dict(req.headers)["kafka_replyTopic"] == b"pay.auth.reply"
    await a.disconnect()


async def test_two_instances_each_get_only_their_own_replies(cluster):
    """Decision 6: group-less reply consumers. Two adapters on one connection
    (two load workers) run 20 concurrent requests each; every reply lands at
    the instance that sent it."""
    a, b = await _connected(), await _connected()
    svc = _echo_responder(cluster)
    try:
        results = await asyncio.gather(
            *[a.execute("request", {"body": {"who": "a", "i": i}}) for i in range(20)],
            *[b.execute("request", {"body": {"who": "b", "i": i}}) for i in range(20)],
        )
    finally:
        svc.cancel()
    assert all(r.success for r in results), [r.error for r in results if not r.success]
    for r in results[:20]:
        assert r.response_payload["data"]["echo"]["who"] == "a"
    for r in results[20:]:
        assert r.response_payload["data"]["echo"]["who"] == "b"
    assert [r.response_payload["data"]["echo"]["i"] for r in results[:20]] == list(range(20))
    await a.disconnect()
    await b.disconnect()


async def test_request_timeout_then_late_reply_is_counted(cluster):
    a = await _connected(request_timeout_sec=0.05)
    svc = _echo_responder(cluster, delay=0.2)
    try:
        sr = await a.execute("request", {"body": {"amount": 1}})
        assert not sr.success
        assert sr.error.startswith("TimeoutError: no reply within 0.05 s on pay.auth.reply")
        for _ in range(100):  # the reply arrives after the step gave up
            if a.late_replies():
                break
            await asyncio.sleep(0.01)
    finally:
        svc.cancel()
    assert a.late_replies() == 1
    from worker.engine.load.outcomes import TIMEOUT, classify_error_text

    assert classify_error_text(sr.error) == TIMEOUT
    await a.disconnect()


async def test_reply_consumer_is_positioned_before_first_produce(cluster):
    """Old replies already on the topic, and one carrying the id we are about
    to use, must not be read: connect() seeks to the end before any produce."""
    cluster.append("pay.auth.reply", b'{"stale": true}', headers=[("kafka_correlationId", b"x")])
    a = await _connected()
    rc = a._reply_consumer
    assert set(rc.seeked_to_end) == set(rc.assignment())
    for tp in rc.assignment():
        assert await rc.position(tp) == len(cluster.topics[tp.topic][tp.partition])
    assert a._reply_consumer.kw["group_id"] is None  # nothing left on the broker
    assert len(a._reply_consumer.assignment()) == 3  # every reply partition
    await a.disconnect()


async def test_request_without_reply_topic_fails_clearly(cluster):
    a = await _connected(reply_topic="")
    sr = await a.execute("request", {"body": {}})
    assert not sr.success and "no reply_topic" in sr.error
    await a.disconnect()


async def test_connect_fails_when_reply_topic_missing(cluster):
    a = KafkaAdapter(_cfg(reply_topic="nope.reply"))
    with pytest.raises(ValueError, match="does not exist"):
        await a.connect()
    assert a._producer is None  # cleaned up, nothing left running


# -- consume -----------------------------------------------------------------


async def test_consume_finds_event_produced_before_the_call(cluster):
    a = await _connected()
    cluster.add_topic("pay.events", 2)
    cluster.append("pay.events", json.dumps({"type": "auth.completed", "cid": "c9"}).encode())
    cluster.append("pay.events", json.dumps({"type": "auth.completed", "cid": "c1"}).encode())
    sr = await a.execute(
        "consume",
        {"topic": "pay.events", "match": {"body.cid": "c1"}, "timeout": 0.3},
    )
    assert sr.success, sr.error
    assert sr.response_payload["data"]["cid"] == "c1"
    assert sr.response_payload["scanned"] == 2
    await a.disconnect()


async def test_consume_waits_for_a_later_event(cluster):
    a = await _connected()
    cluster.add_topic("pay.events", 1)

    async def later():
        await asyncio.sleep(0.05)
        cluster.append("pay.events", b'{"type":"settled"}', key=b"k1", headers=[("h", b"v")])

    asyncio.create_task(later())
    sr = await a.execute(
        "consume",
        {"topic": "pay.events", "match": {"key": "k1", "headers.h": "v"}, "timeout": 1},
    )
    assert sr.success, sr.error
    assert sr.response_payload["body"] == {"type": "settled"}
    await a.disconnect()


async def test_consume_ignores_events_older_than_the_lookback(cluster):
    a = await _connected()
    cluster.add_topic("pay.events", 1)
    cluster.clock_ms = a._connected_ms - 120_000  # two minutes before connect
    cluster.append("pay.events", b'{"cid":"old"}')
    cluster.clock_ms = None
    sr = await a.execute(
        "consume", {"topic": "pay.events", "match": {"body.cid": "old"}, "timeout": 0.1}
    )
    assert not sr.success and "no matching message" in sr.error
    await a.disconnect()


# -- topics: creation and stop-ownership --------------------------------------


async def test_create_topics_creates_missing_with_bounded_retention(cluster):
    cluster.brokers = 3
    a = await _connected(
        topic="new.req", reply_topic="new.rep", create_topics={"partitions": 6}, delete_on_stop=True
    )
    created = {t["name"]: t for t in cluster.created}
    assert set(created) == {"new.req", "new.rep"}
    assert created["new.req"]["partitions"] == 6
    assert created["new.req"]["replication"] == 3  # min(3, brokers)
    assert created["new.req"]["configs"] == {"retention.ms": "3600000"}
    await a.disconnect()
    assert sorted(cluster.deleted) == ["new.rep", "new.req"]


async def test_existing_topics_are_never_deleted(cluster):
    a = await _connected(create_topics={}, delete_on_stop=True)
    await a.disconnect()
    assert cluster.deleted == [] and cluster.created == []


async def test_created_topics_stay_without_delete_on_stop(cluster):
    a = await _connected(topic="keep.req", reply_topic="", create_topics={"replication_factor": 1})
    await a.disconnect()
    assert "keep.req" in cluster.topics and cluster.deleted == []


# -- health ------------------------------------------------------------------


async def test_health_check_true_then_false_when_cluster_down(cluster):
    a = await _connected()
    assert await a.health_check() is True
    await a.disconnect()
    cluster.down = True
    b = KafkaAdapter(_cfg())
    assert await b.health_check() is False


async def test_disconnect_fails_pending_requests(cluster):
    a = await _connected(request_timeout_sec=5)
    task = asyncio.create_task(a.execute("request", {"body": {}}))
    await asyncio.sleep(0.05)
    await a.disconnect()
    sr = await task
    assert not sr.success and "closed" in sr.error
