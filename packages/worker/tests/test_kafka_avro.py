"""The Kafka adapter family with the ``avro`` codec (ADR-0016), against the
in-memory cluster (``kafka_fakes``) and the in-process registry (``avro_fakes``).

What these prove: a produce writes the Schema-Registry framing with the
topic's latest value schema and reports the schema id; consume and request
decode by the id in the header and expose it; a responder matches rules on the
decoded body (a decimal compared with ``gte``) and encodes its reply with the
reply topic's schema; a reply that does not fit is not sent and counts as an
error; a record that is not Avro reaches rules as an error view instead of
stopping the group; a missing subject fails the connect or start before any
Kafka client exists; an unknown codec and avro on NATS are refused; the flow
trace carries the schema id.
"""

import asyncio
import functools

import pytest

pytest.importorskip("aiokafka")
pytest.importorskip("fastavro")

import worker.adapters.kafka.adapter as kafka_adapter
from worker.adapters.kafka.adapter import KafkaAdapter
from worker.adapters.kafka.flow_responder import KafkaFlowResponder
from worker.adapters.kafka.responder import KafkaResponder
from worker.adapters.messaging import avro
from worker.tests.avro_fakes import AUTH_SCHEMA, DECISION_SCHEMA, FakeRegistry
from worker.tests.kafka_fakes import FakeCluster

REGISTRY = {"url": "http://registry:8081"}


@pytest.fixture
def reg(monkeypatch):
    r = FakeRegistry()
    r.auth_id = r.add("pay.auth-value", AUTH_SCHEMA)
    r.reply_id = r.add("pay.auth.reply-value", DECISION_SCHEMA)
    monkeypatch.setattr(
        avro, "AvroCodec", functools.partial(avro.AvroCodec, transport=r.transport())
    )
    return r


@pytest.fixture
def cluster(monkeypatch):
    c = FakeCluster()
    c.add_topic("pay.auth", 3)
    c.add_topic("pay.auth.reply", 3)
    c.install(monkeypatch, kafka_adapter)
    return c


def _client(**extra):
    return KafkaAdapter(
        {
            "adapter": "kafka",
            "host": "broker",
            "topic": "pay.auth",
            "codec": "avro",
            "schema_registry": REGISTRY,
            "request_timeout_sec": 2,
            **extra,
        }
    )


def _responder(**extra):
    return KafkaResponder(
        {
            "protocol": "kafka",
            "host": "broker",
            "topics": ["pay.auth"],
            "group_id": "payprobe.sim.avro",
            "codec": "avro",
            "schema_registry": REGISTRY,
            "reply_topic": "pay.auth.reply",
            "rules": [
                {
                    "when": {"body": {"amount": {"gte": 1000}}},
                    "respond": {"json": {"rrn": "x", "decision": "DECLINE"}},
                },
                {
                    "when": {"body": {"mcc": "7995"}},
                    "respond": {"json": {"rrn": "x", "decision": "MAYBE"}},
                },
            ],
            "default": {"json": {"rrn": "x", "decision": "APPROVE"}},
            "ready_timeout_sec": 2,
            **extra,
        }
    )


AUTH = {"rrn": "123456789012", "amount": "5000.00", "ts": "2026-12-03T10:00:00Z"}


async def _wait(pred, timeout=2.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


async def test_produce_frames_with_the_topic_schema_and_consume_decodes(reg, cluster):
    client = _client()
    await client.connect()
    try:
        sent = await client.execute("produce", {"body": AUTH, "key": "card-1"})
        assert sent.success, sent.error
        assert sent.response_payload["schema_id"] == reg.auth_id
        rec = cluster.records("pay.auth")[0]
        assert rec.value[0] == 0 and rec.value[1:5] == reg.auth_id.to_bytes(4, "big")
        got = await client.execute(
            "consume", {"match": {"body.amount": {"gte": 4999.99}}, "timeout": 1}
        )
        assert got.success, got.error
        body = got.response_payload["data"]
        assert body["amount"] == "5000.00" and body["currency"] == "EUR"
        assert body["ts"] == "2026-12-03T10:00:00Z"
        assert got.response_payload["schema_id"] == reg.auth_id
    finally:
        await client.disconnect()
    # the subject lookup at connect also caches its id: decode costs no second call
    assert reg.calls == ["/subjects/pay.auth-value/versions/latest"]


async def test_a_value_that_does_not_fit_fails_the_step_and_sends_nothing(reg, cluster):
    client = _client()
    await client.connect()
    try:
        res = await client.execute("produce", {"body": {**AUTH, "amount": "1.234"}})
        assert not res.success and "more than 2 decimal place" in res.error
        assert cluster.records("pay.auth") == []
    finally:
        await client.disconnect()


async def test_request_round_trips_through_an_avro_responder(reg, cluster):
    r = _responder()
    await r.start()
    client = _client(reply_topic="pay.auth.reply")
    await client.connect()
    try:
        results = await asyncio.gather(
            client.execute("request", {"body": AUTH}),
            client.execute("request", {"body": {**AUTH, "amount": "10.00"}}),
        )
        assert all(x.success for x in results), [x.error for x in results]
        assert [x.response_payload["data"]["decision"] for x in results] == ["DECLINE", "APPROVE"]
        assert {x.response_payload["reply_schema_id"] for x in results} == {reg.reply_id}
        assert r.received[0]["schema_id"] == reg.auth_id
        assert r.by_rc == {"DECLINE": 1, "APPROVE": 1}
    finally:
        await client.disconnect()
        await r.stop()


async def test_a_reply_that_does_not_fit_is_not_sent(reg, cluster):
    r = _responder()
    await r.start()
    client = _client(reply_topic="pay.auth.reply", request_timeout_sec=0.3)
    await client.connect()
    try:
        res = await client.execute("request", {"body": {**AUTH, "amount": "1", "mcc": "7995"}})
        assert not res.success and "no reply" in res.error
        assert r.errors == 1 and cluster.records("pay.auth.reply") == []
    finally:
        await client.disconnect()
        await r.stop()


async def test_a_record_that_is_not_avro_is_an_error_view_and_the_group_goes_on(reg, cluster):
    r = _responder()
    await r.start()
    try:
        cluster.append("pay.auth", b'{"amount": 5}', headers=[("kafka_replyTopic", b"x")])
        await _wait(lambda: r.received)
        assert "no magic byte" in r.received[0]["body"]["error"]
        assert r.received[0]["schema_id"] is None
        client = _client(reply_topic="pay.auth.reply")
        await client.connect()
        try:
            ok = await client.execute("request", {"body": AUTH})
            assert ok.success and ok.response_payload["data"]["decision"] == "DECLINE"
        finally:
            await client.disconnect()
    finally:
        await r.stop()


async def test_a_missing_subject_fails_before_any_kafka_client(reg, cluster):
    client = _client(topic="pay.unknown")
    with pytest.raises(avro.RegistryError, match="pay.unknown-value"):
        await client.connect()
    r = _responder(reply_topic="pay.nowhere")
    with pytest.raises(avro.RegistryError, match="pay.nowhere-value"):
        await r.start()
    assert cluster.kwargs_seen == []


async def test_unknown_codec_and_avro_on_nats_are_refused(cluster):
    with pytest.raises(ValueError, match="unknown codec 'avr'"):
        await KafkaAdapter({"adapter": "kafka", "host": "b", "codec": "avr"}).connect()
    with pytest.raises(ValueError, match="unknown codec"):
        KafkaResponder({"topics": ["t"], "codec": "protobuf"})
    from worker.adapters.nats.responder import NatsResponder

    with pytest.raises(ValueError, match="Kafka connections only"):
        NatsResponder({"protocol": "nats", "subject": "a", "codec": "avro"})


def test_flow_trace_carries_the_schema_id():
    flow = {"id": "f", "nodes": [{"id": "t", "kind": "trigger"}], "edges": []}
    fr = KafkaFlowResponder({"protocol": "kafka", "topics": ["pay.auth"]}, flow)
    parsed = {"topic": "pay.auth", "body": {"rrn": "1"}, "schema_id": 7}
    assert fr._trace_request(parsed)["schema_id"] == 7
    assert "schema_id" not in fr._trace_request({**parsed, "schema_id": None})


def test_ordering_assertions_compare_numeric_strings_as_numbers():
    a = _client()
    res = {"data": {"amount": "5000.00", "rc": "00", "count": "100", "name": "beta"}}
    checks = [
        {"field": "data.amount", "operator": "gte", "expected": 1000},
        {"field": "data.amount", "operator": "lt", "expected": "10000"},
        {"field": "data.amount", "operator": "gt", "expected": 5000},
        {"field": "data.rc", "operator": "eq", "expected": "00"},
        # two numeric strings: numeric now ("100" > "99"; as text it was false)
        {"field": "data.count", "operator": "gt", "expected": "99"},
        # non-numeric strings still compare as text
        {"field": "data.name", "operator": "gt", "expected": "alpha"},
        {"field": "data.name", "operator": "gt", "expected": 5},
    ]
    passed = [r.passed for r in a.assert_response(res, checks)]
    assert passed == [True, True, False, True, True, True, False]


async def test_a_field_the_schema_lacks_is_dropped(reg):
    codec = avro.AvroCodec({"schema_registry": REGISTRY})
    raw = await codec.encode({**AUTH, "correlation_id": "c-1", "typo": 1}, "pay.auth")
    body, _ = await codec.decode(raw)
    assert "correlation_id" not in body and "typo" not in body and body["rrn"] == AUTH["rrn"]


AVRO_FLOW = {
    "id": "pay-avro",
    "nodes": [
        {"id": "t", "kind": "trigger"},
        {
            "id": "chk",
            "kind": "if",
            "config": {"left": "${request.body.amount}", "operator": "lt", "right": 1000},
        },
        {"id": "ok", "kind": "reply", "payload": {"json": {"rrn": "r", "decision": "APPROVE"}}},
        {"id": "no", "kind": "reply", "payload": {"json": {"rrn": "r", "decision": "DECLINE"}}},
    ],
    "edges": [
        {"source": "t", "source_port": "out", "target": "chk"},
        {"source": "chk", "source_port": "true", "target": "ok"},
        {"source": "chk", "source_port": "false", "target": "no"},
    ],
}


async def test_a_flow_answers_avro_and_correlates_by_a_schema_field(reg, cluster):
    flow = KafkaFlowResponder(
        {
            "protocol": "kafka",
            "host": "broker",
            "topics": ["pay.auth"],
            "group_id": "payprobe.flow.pay-avro",
            "codec": "avro",
            "schema_registry": REGISTRY,
            "reply_topic": "pay.auth.reply",
            "correlation": {"field": "rrn"},
            "ready_timeout_sec": 2,
        },
        AVRO_FLOW,
        run_id="pay-avro",
    )
    await flow.start()
    client = _client(reply_topic="pay.auth.reply")
    await client.connect()
    try:
        a, b = await asyncio.gather(
            client.execute("request", {"body": {**AUTH, "rrn": "r-1", "amount": "10.00"}}),
            client.execute("request", {"body": {**AUTH, "rrn": "r-2", "amount": "5000.00"}}),
        )
        assert a.success and b.success, (a.error, b.error)
        assert a.response_payload["data"]["decision"] == "APPROVE"
        assert b.response_payload["data"]["decision"] == "DECLINE"
        traces = flow.traces()
        assert {t["correlation_id"] for t in traces} == {"r-1", "r-2"}
        assert {t["request"]["schema_id"] for t in traces} == {reg.auth_id}
    finally:
        await client.disconnect()
        await flow.stop()
