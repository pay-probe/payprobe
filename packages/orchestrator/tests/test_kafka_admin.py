"""Kafka admin + diagnostics layer (ADR-0015 decisions 11 and 12), against the
in-memory cluster. The same functions ran against a real apache/kafka:4.3.2
broker on 2026-12-02 (see the ADR's implementation notes).

What these prove: a cluster is addressed by a Kafka connection (a non-Kafka
connection is a 400); topics list / create (bounded retention) / delete;
consumer-group lag = end offset minus committed; the diagnostics layer reports
reachable brokers and a missing topic with a fix hint.
"""

import os

os.environ["DISABLE_SCHEDULER"] = "1"

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

pytest.importorskip("aiokafka")

import worker.adapters.kafka.adapter as kafka_adapter  # noqa: E402
from orchestrator.api import kafka_admin  # noqa: E402
from orchestrator.api import main as m  # noqa: E402
from orchestrator.api.diagnostics import DiagContext, run_diagnostics  # noqa: E402
from orchestrator.api.run_store import RunStore  # noqa: E402
from worker.tests.kafka_fakes import FakeCluster, TopicPartition  # noqa: E402

CONN = {"name": "kafka_auth", "adapter": "kafka", "mode": "outbound", "host": "broker-1",
        "port": 9092, "topic": "pay.auth", "reply_topic": "pay.auth.reply"}


@pytest.fixture
def cluster(monkeypatch):
    c = FakeCluster(brokers=3)
    c.add_topic("pay.auth", 3)
    c.add_topic("__consumer_offsets", 50)  # internal: never listed
    c.install(monkeypatch, kafka_adapter)

    async def fake_get(url):
        if url.endswith("/connections/kafka_auth"):
            return CONN
        if url.endswith("/connections/tcp_sw"):
            return {"name": "tcp_sw", "adapter": "tcp", "host": "h", "port": 1}
        raise AssertionError(url)

    monkeypatch.setattr(m, "_http_get_json", fake_get)
    return c


async def test_cluster_overview_and_topics(cluster):
    view = await m.kafka_cluster("kafka_auth")
    assert view["bootstrap"] == ["broker-1:9092"]
    assert len(view["brokers"]) == 3 and view["topics"] == 1
    topics = (await m.kafka_list_topics("kafka_auth"))["topics"]
    assert topics == [{"name": "pay.auth", "partitions": 3, "replication_factor": 1,
                       "under_replicated": 0}]


async def test_non_kafka_connection_is_400(cluster):
    with pytest.raises(HTTPException) as ei:
        await m.kafka_cluster("tcp_sw")
    assert ei.value.status_code == 400


async def test_create_then_delete_topic(cluster):
    made = await m.kafka_create_topic(m.KafkaTopicCreate(
        connection="kafka_auth", name="pay.events", partitions=6))
    assert made == {"name": "pay.events", "partitions": 6, "replication_factor": 3,
                    "retention_ms": "3600000"}
    assert cluster.configs["pay.events"] == {"retention.ms": "3600000"}
    with pytest.raises(HTTPException) as ei:  # already exists -> 400 with the reason
        await m.kafka_create_topic(m.KafkaTopicCreate(connection="kafka_auth", name="pay.events"))
    assert ei.value.status_code == 400 and "already exists" in ei.value.detail
    assert await m.kafka_delete_topic("pay.events", "kafka_auth") == {"deleted": "pay.events"}
    assert "pay.events" not in cluster.topics


async def test_groups_report_lag(cluster):
    for _ in range(5):
        cluster.append("pay.auth", b"x", partition=0)
    cluster.group_offsets["payprobe.flow.iss"] = {TopicPartition("pay.auth", 0): 2}
    cluster.group_offsets["other.team"] = {TopicPartition("pay.auth", 0): 5}
    out = await m.kafka_list_groups("kafka_auth", prefix="payprobe.")
    assert out["total"] == 2 and out["truncated"] is False
    (g,) = out["groups"]
    assert g["group_id"] == "payprobe.flow.iss" and g["lag"] == 3
    assert g["partitions"] == [{"topic": "pay.auth", "partition": 0, "committed": 2,
                                "end": 5, "lag": 3}]


async def test_unreachable_cluster_is_502(cluster):
    cluster.down = True
    with pytest.raises(HTTPException) as ei:
        await m.kafka_list_topics("kafka_auth")
    assert ei.value.status_code == 502


def _ctx(connections, kafka_probe):
    async def http(url):
        if url.endswith("/connections"):
            return connections
        raise AssertionError(url)

    async def probe(cfg):
        return {"ok": True, "latency_ms": 1, "error": None}

    return DiagContext(
        http_get_json=http, scenario_api_url="http://scenario:8000",
        auth_api_url="http://auth:8300", redis_url=None, mcp_api_url=None,
        assist_api_url=None, run_store=RunStore(":memory:"), listeners=lambda: [],
        probe_connection=probe, connection_effective=m._connection_effective,
        kafka_probe=kafka_probe,
    )


async def test_diagnostics_kafka_layer_finds_a_missing_reply_topic(cluster):
    report = await run_diagnostics(_ctx([CONN], kafka_admin.probe), layers=["kafka"])
    checks = {c["id"]: c for c in report["checks"]}
    assert checks["kafka.reach.kafka_auth"]["status"] == "ok"
    assert "3 broker(s)" in checks["kafka.reach.kafka_auth"]["detail"]
    assert checks["kafka.topic.kafka_auth.pay.auth"]["status"] == "ok"
    missing = checks["kafka.topic.kafka_auth.pay.auth.reply"]
    assert missing["status"] == "fail" and "create_topics" in missing["hint"]
    assert report["status"] == "failing"


async def test_diagnostics_kafka_layer_unreachable_and_empty(cluster):
    cluster.down = True
    report = await run_diagnostics(_ctx([CONN], kafka_admin.probe), layers=["kafka"])
    (check,) = report["checks"]
    assert check["status"] == "fail" and "advertised" in check["hint"]
    empty = await run_diagnostics(_ctx([], kafka_admin.probe), layers=["kafka"])
    assert [c["id"] for c in empty["checks"]] == ["kafka.none"]


async def test_inbound_kafka_connection_skips_the_local_port_probe():
    inbound = {**CONN, "name": "kafka_in", "mode": "inbound"}
    report = await run_diagnostics(_ctx([inbound], None), layers=["connections"])
    assert not any(c["id"].endswith(".listen") for c in report["checks"])


# -- Test connection (ADR-0015 #18, #19): read-only, one verdict with diagnostics --

async def _test(cfg, **kw):
    return await m.test_connection(m.TestConnectionRequest(config=cfg, **kw))


async def test_connection_test_never_creates_topics(cluster):
    cfg = {**CONN, "topic": "pay.new", "reply_topic": "pay.new.reply",
           "create_topics": {"partitions": 3}, "delete_on_stop": True}
    before = set(cluster.topics)
    out = await _test(cfg)
    assert set(cluster.topics) == before and cluster.deleted == []
    assert out["ok"] is True and out["error"] is None
    assert out["kafka"]["will_create"] == ["pay.new", "pay.new.reply"]
    assert "create_topics" in out["detail"]


async def test_connection_test_names_the_missing_topic(cluster):
    out = await _test(CONN)  # pay.auth exists, pay.auth.reply does not
    assert out["ok"] is False
    assert out["error"] == "brokers reachable (3); topic 'pay.auth.reply' does not exist"
    assert "pay.auth: 3 partition(s)" in out["detail"]
    assert "topic_names" not in out["kafka"]  # only on request


async def test_connection_test_checks_inbound_topics(cluster):
    inbound = {"name": "kafka_in", "adapter": "kafka", "mode": "inbound", "host": "broker-1",
               "topics": ["pay.auth", "pay.refund"]}
    out = await _test(inbound)
    assert out["ok"] is False and "'pay.refund'" in out["error"]
    assert out["kafka"]["topics"] == {"pay.auth": 3, "pay.refund": None}


async def test_connection_test_lists_topic_names_on_request(cluster):
    out = await _test({**CONN, "reply_topic": None}, list_topics=True)
    assert out["ok"] is True
    assert out["kafka"]["topic_names"] == ["pay.auth"]  # __consumer_offsets hidden
    assert out["kafka"]["topic_names_truncated"] is False


async def test_connection_test_unreachable_and_no_address(cluster):
    cluster.down = True
    out = await _test(CONN)
    assert out["ok"] is False and out["error"]
    bare = await _test({"adapter": "kafka", "topic": "pay.auth"})
    assert bare == {"ok": False, "latency_ms": 0,
                    "error": "connection has no brokers configured (host or bootstrap_servers)"}


async def test_diagnostics_warns_for_a_topic_create_topics_will_make(cluster):
    cfg = {**CONN, "create_topics": {"partitions": 3}}
    report = await run_diagnostics(_ctx([cfg], kafka_admin.probe), layers=["kafka"])
    checks = {c["id"]: c for c in report["checks"]}
    reply = checks["kafka.topic.kafka_auth.pay.auth.reply"]
    assert reply["status"] == "warn" and "create_topics" in reply["detail"]
    assert set(cluster.topics) == {"pay.auth", "__consumer_offsets"}
