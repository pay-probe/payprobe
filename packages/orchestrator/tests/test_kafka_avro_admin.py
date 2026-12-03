"""Test connection and the diagnostics ``kafka`` layer for an ``avro`` Kafka
connection (ADR-0016 decision 10), against the in-memory cluster and the
in-process Schema Registry.

What these prove: a reachable registry with every value subject present
passes and names the schema ids; a missing subject fails with the topic and
subject named, and diagnostics gives the pin hint; an unreachable registry is
one failure after one call, not one per topic; a registry config error is a
failure, not an exception; a non-avro connection makes no registry call; the
registry is only read.
"""

import functools
import json
import os

os.environ["DISABLE_SCHEDULER"] = "1"

import pytest  # noqa: E402

pytest.importorskip("aiokafka")
pytest.importorskip("fastavro")

import worker.adapters.kafka.adapter as kafka_adapter  # noqa: E402
from orchestrator.api import kafka_admin  # noqa: E402
from orchestrator.api import main as m  # noqa: E402
from orchestrator.api.diagnostics import DiagContext, run_diagnostics  # noqa: E402
from orchestrator.api.run_store import RunStore  # noqa: E402
from worker.adapters.messaging import avro  # noqa: E402
from worker.tests.avro_fakes import AUTH_SCHEMA, DECISION_SCHEMA, FakeRegistry  # noqa: E402
from worker.tests.kafka_fakes import FakeCluster  # noqa: E402

CONN = {"name": "kafka_avro", "adapter": "kafka", "mode": "outbound", "host": "broker-1",
        "port": 9092, "topic": "pay.auth", "reply_topic": "pay.auth.reply", "codec": "avro",
        "schema_registry": {"url": "https://registry:8081",
                            "auth": {"username": "svc", "password": "pw"}}}


@pytest.fixture
def cluster(monkeypatch):
    c = FakeCluster(brokers=3)
    c.add_topic("pay.auth", 3)
    c.add_topic("pay.auth.reply", 3)
    c.install(monkeypatch, kafka_adapter)
    return c


@pytest.fixture
def reg(monkeypatch):
    r = FakeRegistry()
    r.auth_id = r.add("pay.auth-value", AUTH_SCHEMA)
    monkeypatch.setattr(
        avro, "AvroCodec", functools.partial(avro.AvroCodec, transport=r.transport())
    )
    return r


async def _test(cfg):
    return await m.test_connection(m.TestConnectionRequest(config=cfg))


def _ctx(connections):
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
        kafka_probe=kafka_admin.probe,
    )


async def test_every_subject_present_passes_with_the_ids(cluster, reg):
    reply_id = reg.add("pay.auth.reply-value", DECISION_SCHEMA)
    out = await _test(CONN)
    assert out["ok"] is True, out
    assert f"pay.auth-value: schema id {reg.auth_id}" in out["detail"]
    assert out["kafka"]["registry"]["subjects"]["pay.auth.reply"] == {
        "subject": "pay.auth.reply-value", "schema_id": reply_id}
    assert all(c.startswith("/subjects/") for c in reg.calls)  # read-only GETs


async def test_a_missing_subject_fails_naming_topic_and_subject(cluster, reg):
    out = await _test(CONN)
    assert out["ok"] is False
    assert out["error"].startswith("schema registry reachable; topic 'pay.auth.reply' "
                                   "(pay.auth.reply-value)")
    report = await run_diagnostics(_ctx([CONN]), layers=["kafka"])
    checks = {c["id"]: c for c in report["checks"]}
    assert checks["kafka.registry.kafka_avro"]["status"] == "ok"
    assert checks["kafka.subject.kafka_avro.pay.auth"]["status"] == "ok"
    missing = checks["kafka.subject.kafka_avro.pay.auth.reply"]
    assert missing["status"] == "fail" and "avro.value_subjects" in missing["hint"]


async def test_a_pin_satisfies_the_check(cluster, reg):
    pinned = {**CONN, "avro": {"schema_ids": {"pay.auth.reply": reg.auth_id}}}
    out = await _test(pinned)
    assert out["ok"] is True, out
    assert f"pinned id {reg.auth_id}: schema id {reg.auth_id}" in out["detail"]


async def test_an_unreachable_registry_is_one_failure_after_one_call(cluster, reg):
    reg.down = True
    out = await _test(CONN)
    assert out["ok"] is False and "schema registry unreachable" in out["error"]
    assert "pw" not in out["error"] and len(reg.calls) == 1
    report = await run_diagnostics(_ctx([CONN]), layers=["kafka"])
    checks = {c["id"]: c for c in report["checks"]}
    assert checks["kafka.registry.kafka_avro"]["status"] == "fail"
    assert not any(k.startswith("kafka.subject.") for k in checks)


async def test_a_registry_config_error_is_a_failure_not_an_exception(cluster, reg):
    leaky = {**CONN, "schema_registry": {"url": "https://svc:s3cr3t@registry"}}
    out = await _test(leaky)
    assert out["ok"] is False and "must not carry credentials" in out["error"]
    assert "s3cr3t" not in json.dumps(out)
    assert out["kafka"]["registry"]["url"] == "https://registry"
    report = await run_diagnostics(_ctx([{**leaky, "name": "kafka_avro"}]), layers=["kafka"])
    assert "s3cr3t" not in json.dumps(report)
    out = await _test({**CONN, "schema_registry": {"url": "ftp://svc:s3cr3t@registry"}})
    assert out["ok"] is False and "http(s)" in out["error"] and "s3cr3t" not in out["error"]
    out = await _test({**CONN, "schema_registry": {}})
    assert out["ok"] is False and "needs schema_registry.url" in out["error"]
    bad_ca = {"url": "https://registry", "tls": {"ca_pem": "-----BEGIN CERTIFICATE-----x"}}
    out = await _test({**CONN, "schema_registry": bad_ca})
    assert out["ok"] is False and "not a usable PEM certificate" in out["error"]


async def test_a_json_connection_makes_no_registry_call(cluster, reg):
    out = await _test({**CONN, "codec": "json"})
    assert out["ok"] is True and "registry" not in out["kafka"] and reg.calls == []
