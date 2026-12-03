"""KafkaFlowResponder (ADR-0015): a participant flow consuming a Kafka topic
computes its reply by walking a flow graph, and the reply goes out on the
request's reply topic. Hops are tagged 'kafka' and carry topic / partition /
offset / group instead of MTI / DE 39. Also: the fleet flow host builds the
right broker responder and reports a port-less instance as up.
"""

import asyncio
import json

import pytest

pytest.importorskip("aiokafka")

import worker.adapters.kafka.adapter as kafka_adapter
from worker.adapters.kafka.adapter import KafkaAdapter
from worker.adapters.kafka.flow_responder import KafkaFlowResponder
from worker.tests.kafka_fakes import FakeCluster

PAY_FLOW = {
    "id": "pay-kafka",
    "name": "Pay Kafka",
    "nodes": [
        {"id": "t", "kind": "trigger"},
        {
            "id": "chk",
            "kind": "if",
            "config": {"left": "${request.body.amount}", "operator": "lt", "right": 1000},
        },
        {"id": "ok", "kind": "reply", "payload": {"json": {"decision": "APPROVE"}}},
        {"id": "no", "kind": "reply", "payload": {"json": {"decision": "DECLINE"}}},
    ],
    "edges": [
        {"source": "t", "source_port": "out", "target": "chk"},
        {"source": "chk", "source_port": "true", "target": "ok"},
        {"source": "chk", "source_port": "false", "target": "no"},
    ],
}

CFG = {
    "protocol": "kafka",
    "host": "broker",
    "topics": ["pay.auth"],
    "group_id": "payprobe.flow.pay-kafka",
    "ready_timeout_sec": 2,
}


def _parsed(amount, cid="cor-1", header_cid=None):
    body = {"amount": amount}
    if cid is not None:
        body["correlation_id"] = cid
    return {
        "topic": "pay.auth",
        "partition": 1,
        "offset": 42,
        "key": "card-1",
        "headers": {},
        "body": body,
        "correlation": header_cid,
        "reply_topic": "pay.auth.reply",
        "raw": b"",
        "raw_key": b"card-1",
    }


async def test_flow_reply_and_trace_shape():
    r = KafkaFlowResponder(dict(CFG), PAY_FLOW, run_id="pay-kafka")
    r._flow_name = "Pay Kafka"
    action = await r._resolve_async(_parsed(500))
    assert action["json"]["decision"] == "APPROVE"
    (hop,) = r.traces("cor-1")
    assert hop["kind"] == "kafka" and hop["mti"] == "pay.auth"
    req = hop["request"]
    assert (req["topic"], req["partition"], req["offset"]) == ("pay.auth", 1, 42)
    assert req["group"] == "payprobe.flow.pay-kafka"
    assert req["reply_topic"] == "pay.auth.reply" and req["key"] == "card-1"
    assert hop["port"] is None


async def test_flow_declines_over_limit():
    r = KafkaFlowResponder(dict(CFG), PAY_FLOW, run_id="pay-kafka")
    assert (await r._resolve_async(_parsed(2500)))["json"]["decision"] == "DECLINE"


async def test_correlation_falls_back_to_the_header_then_mints():
    r = KafkaFlowResponder(dict(CFG), PAY_FLOW, run_id="pay-kafka")
    await r._resolve_async(_parsed(1, cid=None, header_cid=b"hdr-7"))
    assert r.traces("hdr-7")
    await r._resolve_async(_parsed(1, cid=None))
    assert len(r.traces()) == 2 and r.traces()[-1]["correlation_id"]


async def test_flow_answers_a_real_request_end_to_end(monkeypatch):
    cluster = FakeCluster()
    cluster.add_topic("pay.auth", 3)
    cluster.add_topic("pay.auth.reply", 3)
    cluster.install(monkeypatch, kafka_adapter)
    r = KafkaFlowResponder(dict(CFG), PAY_FLOW, run_id="pay-kafka")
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
        a, b = await asyncio.gather(
            client.execute("request", {"body": {"amount": 10, "correlation_id": "x1"}}),
            client.execute("request", {"body": {"amount": 9999, "correlation_id": "x2"}}),
        )
        assert a.response_payload["data"] == {"decision": "APPROVE"}
        assert b.response_payload["data"] == {"decision": "DECLINE"}
        assert {h["correlation_id"] for h in r.traces()} == {"x1", "x2"}
        assert json.loads(cluster.records("pay.auth")[0].value)["correlation_id"] in ("x1", "x2")
    finally:
        await client.disconnect()
        await r.stop()


def test_fleet_host_builds_broker_responders():
    from worker.adapters.nats.flow_responder import NatsFlowResponder
    from worker.flow_host import _build_responder

    kafka = _build_responder({"config": dict(CFG), "flow": PAY_FLOW, "flow_id": "f"})
    assert isinstance(kafka, KafkaFlowResponder)
    pytest.importorskip("nats")
    nats = _build_responder(
        {"config": {"protocol": "nats", "subject": "pay.auth"}, "flow": PAY_FLOW, "flow_id": "f"}
    )
    assert isinstance(nats, NatsFlowResponder)


def test_fleet_host_reports_a_portless_listener_as_up():
    from worker.flow_host import _Hosted

    class PortLess:
        port = None

        def __init__(self, live):
            self._live = live
            self.received: list = []

        def listening(self):
            return self._live

    up = _Hosted("run", {"instance_id": "i1"}, PortLess(True)).advertisement("h", "10.0.0.1")
    down = _Hosted("run", {"instance_id": "i2"}, PortLess(False)).advertisement("h", "10.0.0.1")
    assert (up["status"], down["status"]) == ("up", "down")
