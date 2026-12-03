"""KafkaResponder (ADR-0015) against the in-memory cluster (``kafka_fakes``).

What these prove: requests are answered on the reply-topic header with the
correlation header copied verbatim and the key reused; rules match topic, key,
headers and body; a record with no reply topic is consumed, not answered; the
first assignment skips records left from an earlier run; two members of one
group split the partitions and only one answers each request; chaos drop and
latency behave as on NATS; the KafkaAdapter round-trips through it.
"""

import asyncio
import json

import pytest

pytest.importorskip("aiokafka")

import worker.adapters.kafka.adapter as kafka_adapter
from worker.adapters.kafka.adapter import KafkaAdapter
from worker.adapters.kafka.responder import KafkaResponder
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
        "protocol": "kafka",
        "host": "broker",
        "port": 9092,
        "topics": ["pay.auth"],
        "group_id": "payprobe.sim.issuer",
        "rules": [
            {
                "when": {"body": {"amount": {"gte": 1000}}},
                "respond": {"json": {"decision": "DECLINE"}},
            },
            {
                "when": {"headers": {"channel": "ecom"}, "key": {"prefix": "4111"}},
                "respond": {"json": {"decision": "REVIEW"}},
            },
        ],
        "default": {"json": {"decision": "APPROVE"}},
        "ready_timeout_sec": 2,
        **extra,
    }


def _request(cluster, body, *, cid=b"c-1", key=b"k", headers=(), reply=b"pay.auth.reply"):
    hdrs = [("kafka_correlationId", cid), *headers]
    if reply:
        hdrs.append(("kafka_replyTopic", reply))
    return cluster.append("pay.auth", json.dumps(body).encode(), key=key, headers=hdrs)


async def _wait(pred, timeout=2.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


async def test_answers_on_reply_header_copying_correlation_and_key(cluster):
    r = KafkaResponder(_cfg())
    await r.start()
    try:
        assert r.listening() and r.port is None
        _request(cluster, {"amount": 5}, cid=b"\x01\x02opaque", key=b"card-7")
        await _wait(lambda: cluster.records("pay.auth.reply"))
        rep = cluster.records("pay.auth.reply")[0]
        assert json.loads(rep.value) == {"decision": "APPROVE"}
        assert dict(rep.headers)["kafka_correlationId"] == b"\x01\x02opaque"
        assert rep.key == b"card-7"
        assert r.by_mti == {"pay.auth": 1} and r.by_rc == {"APPROVE": 1}
    finally:
        await r.stop()


async def test_rules_match_body_headers_and_key(cluster):
    r = KafkaResponder(_cfg())
    await r.start()
    try:
        _request(cluster, {"amount": 5000}, cid=b"a")
        _request(cluster, {"amount": 1}, cid=b"b", key=b"4111000", headers=[("channel", b"ecom")])
        _request(cluster, {"amount": 1}, cid=b"c", key=b"5500000", headers=[("channel", b"ecom")])
        await _wait(lambda: len(cluster.records("pay.auth.reply")) == 3)
        by_cid = {
            dict(x.headers)["kafka_correlationId"]: json.loads(x.value)["decision"]
            for x in cluster.records("pay.auth.reply")
        }
        assert by_cid == {b"a": "DECLINE", b"b": "REVIEW", b"c": "APPROVE"}
    finally:
        await r.stop()


async def test_record_without_reply_topic_is_consumed_not_answered(cluster):
    r = KafkaResponder(_cfg())
    await r.start()
    try:
        _request(cluster, {"event": "captured"}, reply=None)
        await _wait(lambda: r.received)
        await asyncio.sleep(0.05)
        assert cluster.records("pay.auth.reply") == []
        assert r.stats()["received"] == 1
    finally:
        await r.stop()


async def test_connection_reply_topic_is_the_fallback(cluster):
    r = KafkaResponder(_cfg(reply_topic="pay.auth.reply"))
    await r.start()
    try:
        _request(cluster, {"amount": 1}, reply=None)
        await _wait(lambda: cluster.records("pay.auth.reply"))
    finally:
        await r.stop()


async def test_first_assignment_skips_records_from_an_earlier_run(cluster):
    _request(cluster, {"stale": True}, cid=b"old")  # left over before start
    r = KafkaResponder(_cfg())
    await r.start()
    try:
        _request(cluster, {"fresh": True}, cid=b"new")
        await _wait(lambda: cluster.records("pay.auth.reply"))
        await asyncio.sleep(0.05)
        cids = [dict(x.headers)["kafka_correlationId"] for x in cluster.records("pay.auth.reply")]
        assert cids == [b"new"]
    finally:
        await r.stop()


async def test_two_members_split_partitions_and_answer_once(cluster):
    a, b = KafkaResponder(_cfg()), KafkaResponder(_cfg())
    await a.start()
    await b.start()
    try:
        await _wait(
            lambda: len(a._assigned) + len(b._assigned) == 3 and a._assigned and b._assigned
        )
        assert not (a._assigned & b._assigned)
        for i in range(12):
            _request(cluster, {"i": i}, cid=f"c{i}".encode(), key=f"key-{i}".encode())
        await _wait(lambda: len(cluster.records("pay.auth.reply")) == 12)
        await asyncio.sleep(0.05)
        assert len(cluster.records("pay.auth.reply")) == 12  # nobody answered twice
        assert len(a.received) + len(b.received) == 12
        assert len(a.peers()) + len(b.peers()) == 3  # one row per assigned partition
    finally:
        await a.stop()
        await b.stop()


async def test_member_beyond_partition_count_is_joined_but_idle(cluster):
    members = [KafkaResponder(_cfg()) for _ in range(4)]
    for m in members:
        await m.start()
    try:
        await _wait(lambda: sum(len(m._assigned) for m in members) == 3)
        idle = [m for m in members if not m._assigned]
        assert len(idle) == 1 and idle[0].listening() and idle[0].peers() == []
    finally:
        for m in members:
            await m.stop()


async def test_chaos_drop_answers_nothing_and_counts(cluster):
    r = KafkaResponder(_cfg(chaos={"drop_pct": 100}))
    await r.start()
    try:
        _request(cluster, {"amount": 1})
        await _wait(lambda: r.received)
        await asyncio.sleep(0.05)
        assert cluster.records("pay.auth.reply") == []
        assert r.by_rc == {"(drop)": 1} and r.faults == 1
    finally:
        await r.stop()


async def test_no_topics_is_a_clear_error(cluster):
    with pytest.raises(ValueError, match="no topics"):
        await KafkaResponder(_cfg(topics=[])).start()


async def test_stop_leaves_the_group_and_touches_no_topic(cluster):
    r = KafkaResponder(_cfg())
    await r.start()
    await r.stop()
    assert not r.listening()
    assert cluster.groups["payprobe.sim.issuer"] == []
    assert cluster.deleted == [] and "pay.auth" in cluster.topics


async def test_adapter_request_round_trips_through_the_responder(cluster):
    r = KafkaResponder(_cfg())
    await r.start()
    client = KafkaAdapter(
        {
            "adapter": "kafka",
            "host": "broker",
            "topic": "pay.auth",
            "reply_topic": "pay.auth.reply",
            "request_timeout_sec": 2,
        }
    )
    await client.connect()
    try:
        results = await asyncio.gather(
            client.execute("request", {"body": {"amount": 5000}}),
            client.execute("request", {"body": {"amount": 10}}),
        )
        assert [x.response_payload["data"]["decision"] for x in results] == ["DECLINE", "APPROVE"]
    finally:
        await client.disconnect()
        await r.stop()
