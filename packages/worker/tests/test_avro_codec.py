"""The Avro codec core (ADR-0016), against the in-process registry.

What these prove: the value mapping table both ways (decision 7) and that a
decoded body passes json.dumps; decode then encode gives the same bytes; an
over-scale decimal is refused, never rounded; every undecodable message
becomes an error view instead of raising (decision 8); one registry call per
id and per subject however many messages or concurrent callers (decision 6),
and a failure is remembered for the negative-cache window; registry
credentials go in headers, never the URL, and never into an error message
(decision 9); unknown codec names and avro outside Kafka are refused
(decision 2).
"""

import asyncio
import json

import pytest

pytest.importorskip("fastavro")
pytest.importorskip("httpx")

from worker.adapters.messaging import avro, codecs
from worker.tests.avro_fakes import AUTH_SCHEMA, FakeRegistry, registry_config

ALL_TYPES = {
    "type": "record",
    "name": "AllTypes",
    "namespace": "pay.test",
    "fields": [
        {
            "name": "amount",
            "type": {"type": "bytes", "logicalType": "decimal", "precision": 12, "scale": 2},
        },
        {
            "name": "fee",
            "type": {
                "type": "fixed",
                "name": "Fee",
                "size": 8,
                "logicalType": "decimal",
                "precision": 10,
                "scale": 3,
            },
        },
        {"name": "ts", "type": {"type": "long", "logicalType": "timestamp-millis"}},
        {"name": "ts_us", "type": {"type": "long", "logicalType": "timestamp-micros"}},
        {"name": "day", "type": {"type": "int", "logicalType": "date"}},
        {"name": "at", "type": {"type": "int", "logicalType": "time-millis"}},
        {"name": "id", "type": {"type": "string", "logicalType": "uuid"}},
        {"name": "raw", "type": "bytes"},
        {"name": "tag", "type": {"type": "fixed", "name": "Tag", "size": 2}},
        {"name": "count", "type": "int"},
        {"name": "total", "type": "long"},
        {"name": "ratio", "type": "double"},
        {"name": "ok", "type": "boolean"},
        {"name": "code", "type": {"type": "enum", "name": "Code", "symbols": ["A", "B"]}},
        {"name": "note", "type": ["null", "string"], "default": None},
        {"name": "items", "type": {"type": "array", "items": "string"}},
        {"name": "limits", "type": {"type": "map", "values": "long"}},
        {
            "name": "card",
            "type": {
                "type": "record",
                "name": "Card",
                "fields": [{"name": "bin", "type": "string"}],
            },
        },
        {"name": "card2", "type": ["null", "Card"], "default": None},
    ],
}

INPUT = {
    "amount": "1500.5",
    "fee": 0.25,
    "ts": "2026-12-03T10:15:30.123Z",
    "ts_us": 1733220930123456,
    "day": "2026-12-03",
    "at": "10:15:30.250",
    "id": "6f1c2e1a-1111-4c4c-8888-123456789abc",
    "raw": "0a0b0c",
    "tag": "beef",
    "count": "100",
    "total": 7,
    "ratio": "0.5",
    "ok": "true",
    "code": "B",
    "note": None,
    "items": ["x", "y"],
    "limits": {"daily": "5000"},
    "card": {"bin": "411111"},
    "card2": {"bin": "550000"},
}

EXPECTED = {
    "amount": "1500.50",
    "fee": "0.250",
    "ts": "2026-12-03T10:15:30.123000Z",
    "ts_us": "2024-12-03T10:15:30.123456Z",
    "day": "2026-12-03",
    "at": "10:15:30.250000",
    "id": "6f1c2e1a-1111-4c4c-8888-123456789abc",
    "raw": "0a0b0c",
    "tag": "beef",
    "count": 100,
    "total": 7,
    "ratio": 0.5,
    "ok": True,
    "code": "B",
    "note": None,
    "items": ["x", "y"],
    "limits": {"daily": 5000},
    "card": {"bin": "411111"},
    "card2": {"bin": "550000"},
}


@pytest.fixture
def reg():
    return FakeRegistry()


def _codec(reg, **extra):
    return avro.AvroCodec({**registry_config(), **extra}, transport=reg.transport())


async def test_mapping_table_both_ways_and_json_safe(reg):
    reg.add("pay.all-value", ALL_TYPES)
    c = _codec(reg)
    raw = await c.encode(INPUT, "pay.all")
    body, sid = await c.decode(raw)
    assert sid == 1 and body == EXPECTED
    json.dumps(body)  # traces, the load bus and the run store carry it


async def test_decode_then_encode_gives_the_same_bytes(reg):
    reg.add("pay.all-value", ALL_TYPES)
    c = _codec(reg)
    first = await c.encode(INPUT, "pay.all")
    body, _ = await c.decode(first)
    assert await c.encode(body, "pay.all") == first


async def test_wire_framing_is_magic_byte_then_big_endian_id(reg):
    for _ in range(299):
        reg.add("filler-value", {"type": "string"})
    sid = reg.add("pay.auth-value", AUTH_SCHEMA)
    assert sid == 300
    raw = await _codec(reg).encode({"rrn": "123456789012", "amount": "10.00", "ts": 0}, "pay.auth")
    assert raw[0] == 0 and raw[1:5] == (300).to_bytes(4, "big")


async def test_missing_field_takes_the_schema_default(reg):
    reg.add("pay.auth-value", AUTH_SCHEMA)
    c = _codec(reg)
    body, _ = await c.decode(await c.encode({"rrn": "1", "amount": 1, "ts": 0}, "pay.auth"))
    assert body["currency"] == "EUR" and body["mcc"] is None and body["amount"] == "1.00"


@pytest.mark.parametrize(
    ("payload", "needle"),
    [
        ({"rrn": "1", "amount": "1.234", "ts": 0}, "more than 2 decimal place"),
        ({"rrn": "1", "amount": "12345678901.00", "ts": 0}, "significant digit"),
        ({"rrn": "1", "amount": "ten", "ts": 0}, "not a decimal number"),
        ({"rrn": "1", "amount": "1", "ts": "yesterday"}, "not an ISO 8601 timestamp"),
        ({"rrn": 7, "amount": "1", "ts": 0}, "$.rrn: expected a string"),
        ({"amount": "1", "ts": 0}, "does not fit schema"),
    ],
)
async def test_values_that_do_not_fit_are_refused_with_the_field(reg, payload, needle):
    reg.add("pay.auth-value", AUTH_SCHEMA)
    with pytest.raises(avro.AvroError, match=needle.replace("$", r"\$")):
        await _codec(reg).encode(payload, "pay.auth")


async def test_every_undecodable_message_is_an_error_view(reg):
    good = reg.add("pay.auth-value", AUTH_SCHEMA)
    proto = reg.add("pay.proto-value", "syntax = 'proto3';", schema_type="PROTOBUF")
    refs = reg.add("pay.refs-value", AUTH_SCHEMA, references=[{"name": "x"}])
    c = _codec(reg)

    def framed(sid, body=b""):
        return bytes([0]) + sid.to_bytes(4, "big") + body

    cases = {
        "plain json": (b'{"rrn":"1"}', "no magic byte"),
        "unknown id": (framed(999), "404"),
        "protobuf": (framed(proto), "PROTOBUF, not AVRO"),
        "references": (framed(refs), "schema references"),
        "corrupt body": (framed(good, b"\xff\xff\xff"), f"schema {good} failed"),
    }
    for label, (raw, needle) in cases.items():
        body, _ = await c.decode(raw)
        assert needle in body["error"], label
        assert body["hex"] == raw.hex() and body["len"] == len(raw)
    reg.down = True
    other = _codec(reg)
    body, sid = await other.decode(framed(good))
    assert sid == good and "unreachable" in body["error"]


async def test_one_registry_call_per_id_and_subject(reg):
    reg.add("pay.auth-value", AUTH_SCHEMA)
    c = _codec(reg)
    raws = [await c.encode({"rrn": str(i), "amount": i, "ts": 0}, "pay.auth") for i in range(50)]
    assert reg.calls == ["/subjects/pay.auth-value/versions/latest"]
    fresh = _codec(reg)  # a second instance (another worker) decodes them all at once
    reg.calls.clear()
    out = await asyncio.gather(*(fresh.decode(r) for r in raws))
    assert reg.calls == ["/schemas/ids/1"]
    assert [b["rrn"] for b, _ in out] == [str(i) for i in range(50)]


async def test_a_failed_lookup_is_remembered_then_retried(reg, monkeypatch):
    c = _codec(reg)
    for _ in range(5):
        with pytest.raises(avro.RegistryError, match="not found"):
            await c.encode({"rrn": "1"}, "pay.missing")
    assert len(reg.calls) == 1
    monkeypatch.setattr(avro, "NEGATIVE_TTL_SEC", 0.0)
    c.registry._failed.clear()
    reg.add("pay.missing-value", AUTH_SCHEMA)
    assert await c.encode({"rrn": "1", "amount": 1, "ts": 0}, "pay.missing")
    assert len(reg.calls) == 2


async def test_pins_choose_the_subject_or_the_id(reg):
    reg.add("pay.auth-value", {"type": "string"})
    pinned = reg.add("auth-events-v2", AUTH_SCHEMA)
    by_subject = _codec(reg, avro={"value_subjects": {"pay.auth": "auth-events-v2"}})
    raw = await by_subject.encode({"rrn": "1", "amount": 1, "ts": 0}, "pay.auth")
    assert raw[1:5] == pinned.to_bytes(4, "big")
    by_id = _codec(reg, avro={"schema_ids": {"pay.auth": pinned}})
    assert (await by_id.encode({"rrn": "1", "amount": 1, "ts": 0}, "pay.auth"))[1:5] == raw[1:5]
    assert by_subject.subject_for("other") == "other-value"


async def test_prepare_fails_the_connect_on_a_missing_subject(reg):
    with pytest.raises(avro.RegistryError, match="Subject 'pay.none-value' not found"):
        await _codec(reg).prepare(["pay.none"])


async def test_registry_auth_and_url_rules(reg):
    reg.add("pay.auth-value", AUTH_SCHEMA)
    basic = _codec(reg)
    basic.registry = avro.SchemaRegistry(
        {"url": "https://registry:8081", "auth": {"username": "svc", "password": "pw"}},
        transport=reg.transport(),
    )
    await basic.prepare(["pay.auth"])
    assert reg.last_headers["authorization"].startswith("Basic ")
    bearer = avro.SchemaRegistry(
        {"url": "https://registry:8081", "auth": {"token": "t0k"}}, transport=reg.transport()
    )
    await bearer.subject_version("pay.auth-value")
    assert reg.last_headers["authorization"] == "Bearer t0k"
    with pytest.raises(ValueError, match="must not carry credentials"):
        avro.SchemaRegistry({"url": "https://svc:pw@registry:8081"})
    with pytest.raises(ValueError, match="needs schema_registry.url"):
        avro.SchemaRegistry({})
    with pytest.raises(ValueError, match="http"):
        avro.SchemaRegistry({"url": "ftp://registry"})


async def test_registry_errors_are_capped_and_carry_no_secret(reg):
    secret = avro.SchemaRegistry(
        {"url": "https://registry:8081", "auth": {"username": "svc", "password": "s3cr3t-pw"}},
        transport=reg.transport(),
    )
    with pytest.raises(avro.RegistryError) as ei:
        await secret.subject_version("x" * 600)
    assert "s3cr3t-pw" not in str(ei.value)
    assert len(str(ei.value)) < 1000
    reg.down = True
    with pytest.raises(avro.RegistryError) as down:
        await secret.schema_by_id(5)
    assert "s3cr3t-pw" not in str(down.value) and "unreachable" in str(down.value)


def test_codec_names_are_checked():
    assert codecs.check(None, "kafka") == "json"
    assert codecs.check("AVRO", "kafka") == "avro"
    with pytest.raises(ValueError, match="unknown codec 'protobuf'"):
        codecs.check("protobuf", "kafka")
    with pytest.raises(ValueError, match="Kafka connections only"):
        codecs.check("avro", "nats")
    with pytest.raises(ValueError, match="AvroCodec"):
        codecs.encode({"a": 1}, "avro")
    assert "AvroCodec" in codecs.decode(b"\x00\x00", "avro")["error"]


def test_missing_fastavro_is_refused_not_json(monkeypatch):
    import builtins

    real = builtins.__import__

    def no_fastavro(name, *a, **k):
        if name == "fastavro":
            raise ModuleNotFoundError("No module named 'fastavro'")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_fastavro)
    with pytest.raises(ValueError, match="kafka extra"):
        codecs.check("avro", "kafka")
