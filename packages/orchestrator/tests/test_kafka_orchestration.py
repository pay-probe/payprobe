"""Kafka in the orchestrator (ADR-0015).

What these prove: Kafka participants plan port-less and start with the
per-flow default group (instances share it); two different flows on one topic
without explicit groups are a 409 before anything starts; explicit groups
(same = balanced, different = fan-out) are legal; a saved Kafka simulator gets
``payprobe.sim.<id>``; the network map draws a producer -> consumer edge by
topic and keeps a NATS subject and a Kafka topic of the same name apart; an
unbound kafka step defaults to a Kafka connection, never to ISO 8583.
"""

import os

os.environ["DISABLE_SCHEDULER"] = "1"

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

pytest.importorskip("aiokafka")

import worker.adapters.kafka.adapter as kafka_adapter  # noqa: E402
from orchestrator.api import main as m  # noqa: E402
from worker.tests.kafka_fakes import FakeCluster  # noqa: E402

_FLOW_NODES = [{"id": "t", "kind": "trigger"},
               {"id": "r", "kind": "reply", "payload": {"json": {"ok": True}}}]
_FLOW_EDGES = [{"source": "t", "source_port": "out", "target": "r"}]


def _flow(fid, connection):
    return {"id": fid, "trigger": {"connection": connection},
            "nodes": _FLOW_NODES, "edges": _FLOW_EDGES}


def _conn(name, topic="pay.auth", **extra):
    return {"name": name, "adapter": "kafka", "mode": "inbound",
            "host": "broker-1", "port": 9092, "topic": topic, **extra}


def _fake_get_for(net, plan, flows, conns):
    nid = net["id"]

    async def fake_get(url):
        if url.endswith(f"/network-flows/{nid}/plan"):
            return plan
        if url.endswith(f"/network-flows/{nid}"):
            return net
        for fid, doc in flows.items():
            if url.endswith(f"/participant-flows/{fid}"):
                return doc
        for cname, doc in conns.items():
            if url.endswith(f"/connections/{cname}"):
                return doc
        if url.endswith("/participant-groups"):
            return []
        raise AssertionError(f"unexpected fetch: {url}")

    return fake_get


def _plan(*entries):
    return {"participants": [
        {"node_id": f, "flow_id": f, "instances": n, "port": None} for f, n in entries
    ], "initiators": [], "warnings": []}


@pytest.fixture
def cluster(monkeypatch):
    c = FakeCluster()
    c.add_topic("pay.auth", 3)
    c.install(monkeypatch, kafka_adapter)
    m.PARTICIPANTS.clear()
    m.TOPOLOGY_RUNS.clear()
    yield c
    m.PARTICIPANTS.clear()
    m.TOPOLOGY_RUNS.clear()


async def test_kafka_instances_are_portless_and_share_the_flow_group(monkeypatch, cluster):
    net = {"id": "kn1", "name": "kafka net"}
    monkeypatch.setattr(m, "_http_get_json", _fake_get_for(
        net, _plan(("iss", 3)), {"iss": _flow("iss", "auth_in")}, {"auth_in": _conn("auth_in")}))
    started = await m.start_network_flow("kn1")
    try:
        assert len(started["participants"]) == 3
        assert all(p["port"] is None for p in started["participants"])
        groups = {r.group_id for r in m.PARTICIPANTS.values()}
        assert groups == {"payprobe.flow.iss"}
        assert all(r.listening() for r in m.PARTICIPANTS.values())
        eps = {e["endpoint"] for e in m._run_endpoints(m.TOPOLOGY_RUNS[started["id"]])}
        assert eps == {"kafka:pay.auth@payprobe.flow.iss"}
    finally:
        await m.stop_topology(started["id"])
    assert len(m.PARTICIPANTS) == 0
    assert cluster.deleted == []  # stop never touches the cluster's topics


async def test_two_flows_same_topic_without_groups_is_409(monkeypatch, cluster):
    net = {"id": "kn2", "name": "kn2"}
    monkeypatch.setattr(m, "_http_get_json", _fake_get_for(
        net, _plan(("a", 1), ("b", 1)),
        {"a": _flow("a", "ca"), "b": _flow("b", "cb")},
        {"ca": _conn("ca"), "cb": _conn("cb")}))
    with pytest.raises(HTTPException) as ei:
        await m.start_network_flow("kn2")
    assert ei.value.status_code == 409
    assert "topic collision" in str(ei.value.detail)
    assert len(m.PARTICIPANTS) == 0  # nothing started


async def test_one_explicit_group_and_one_default_is_still_409(monkeypatch, cluster):
    net = {"id": "kn3", "name": "kn3"}
    monkeypatch.setattr(m, "_http_get_json", _fake_get_for(
        net, _plan(("a", 1), ("b", 1)),
        {"a": _flow("a", "ca"), "b": _flow("b", "cb")},
        {"ca": _conn("ca", group_id="issuers"), "cb": _conn("cb")}))
    with pytest.raises(HTTPException) as ei:
        await m.start_network_flow("kn3")
    assert ei.value.status_code == 409


@pytest.mark.parametrize("ga,gb", [("issuers", "issuers"), ("issuers", "audit")])
async def test_explicit_groups_balance_or_fan_out(monkeypatch, cluster, ga, gb):
    net = {"id": "kn4", "name": "kn4"}
    monkeypatch.setattr(m, "_http_get_json", _fake_get_for(
        net, _plan(("a", 1), ("b", 1)),
        {"a": _flow("a", "ca"), "b": _flow("b", "cb")},
        {"ca": _conn("ca", group_id=ga), "cb": _conn("cb", group_id=gb)}))
    started = await m.start_network_flow("kn4")
    try:
        assert {r.group_id for r in m.PARTICIPANTS.values()} == {ga, gb}
    finally:
        await m.stop_topology(started["id"])


async def test_different_topics_never_collide(monkeypatch, cluster):
    cluster.add_topic("pay.reversal", 1)
    net = {"id": "kn5", "name": "kn5"}
    monkeypatch.setattr(m, "_http_get_json", _fake_get_for(
        net, _plan(("a", 1), ("b", 1)),
        {"a": _flow("a", "ca"), "b": _flow("b", "cb")},
        {"ca": _conn("ca"), "cb": _conn("cb", topic="pay.reversal")}))
    started = await m.start_network_flow("kn5")
    await m.stop_topology(started["id"])


async def test_saved_simulator_gets_its_own_group(monkeypatch, cluster):
    m.SIMULATORS.pop("kafka-iss", None)

    async def no_drop(*a, **k):
        return None

    r = await m._start_responder(
        "kafka-iss", "Kafka issuer",
        {"protocol": "kafka", "host": "broker-1", "topics": ["pay.auth"], "ready_timeout_sec": 2},
    )
    try:
        assert r.group_id == "payprobe.sim.kafka-iss"
        assert r.listening() and r.port is None
    finally:
        await r.stop()
        m.SIMULATORS.pop("kafka-iss", None)


class _Live:
    def __init__(self, label, protocol, *, topics=(), subjects=(), downstream=None):
        self.protocol = protocol
        self.port = None
        self.topics = list(topics)
        self.subjects = list(subjects)
        self.group_id = "g"
        self.queue_group = ""
        self.received, self.by_rc, self.by_mti = [], {}, {}
        self._label = self._flow_name = label
        self._flow_id = label
        self._topology_run = None
        self._downstream = downstream or {}
        self.flow = {}

    def peers(self):
        return []

    def listening(self):
        return True

    def channels(self):
        if self.protocol == "kafka":
            return [f"kafka:{t}" for t in self.topics]
        return [f"nats:{s}" for s in self.subjects]


async def test_map_edge_by_topic_and_no_cross_broker_match(monkeypatch):
    m.SIMULATORS.clear()
    m.PARTICIPANTS.clear()
    m.SIMULATORS["kiss"] = _Live("Kafka issuer", "kafka", topics=["pay.auth"])
    m.SIMULATORS["niss"] = _Live("NATS issuer", "nats", subjects=["pay.auth"])
    m.PARTICIPANTS["sw"] = _Live(
        "switch", "iso8583",
        downstream={"bus": {"adapter": "kafka", "topic": "pay.auth"}})

    async def no_http(url):
        return []

    async def no_groups():
        return {}

    monkeypatch.setattr(m, "_http_get_json", no_http)
    monkeypatch.setattr(m, "_load_groups_index", no_groups)
    monkeypatch.setattr(m.simulator_store, "list", lambda: [])
    try:
        graph = await m.network_graph()
        targets = {e["target"] for e in graph["edges"] if e["source"] == "pt:sw"}
        assert targets == {"sim:kiss"}  # the Kafka issuer, not the NATS one
    finally:
        m.SIMULATORS.clear()
        m.PARTICIPANTS.clear()


def test_broker_channels_of_configs():
    assert m._broker_channels_of({"adapter": "kafka", "topic": "a"}) == ["kafka:a"]
    assert m._broker_channels_of({"protocol": "kafka", "topics": ["a", "b"]}) == [
        "kafka:a", "kafka:b"]
    assert m._broker_channels_of({"adapter": "nats", "subject": "a"}) == ["nats:a"]
    assert m._broker_channels_of({"adapter": "tcp", "host": "h"}) == []


def test_unbound_broker_steps_default_to_their_own_type():
    assert m._target_type_key("kafka") == "kafka"
    assert m._target_type_key("nats") == "nats"
    assert m._target_type_key("switch") == "tcp/iso8583"


def test_playground_client_config_for_a_kafka_responder():
    r = _Live("k", "kafka", topics=["pay.auth"])
    r.config = {"host": "broker-1", "port": 9092, "reply_topic": "pay.auth.reply"}
    cfg = m._client_config_for_responder(r)
    assert cfg == {"adapter": "kafka", "topic": "pay.auth", "reply_topic": "pay.auth.reply",
                   "host": "broker-1", "port": 9092}
