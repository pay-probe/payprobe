"""Kafka connections (ADR-0015) in the registry: the adapter is accepted, the
SASL password under ``auth`` is encrypted at rest and listed masked in the
vault (invariant #8; the connections API itself returns plaintext by design,
the orchestrator runs from it), and the step catalog offers the kafka target."""

import json

from api.connection_store import ConnectionDraft, ConnectionStore, type_key
from api.crypto import SecretBox, fingerprint


def _draft(**extra) -> ConnectionDraft:
    return ConnectionDraft(
        adapter="kafka",
        host="broker-1",
        port=9092,
        topic="pay.auth",
        reply_topic="pay.auth.reply",
        security_protocol="SASL_SSL",
        sasl_mechanism="SCRAM-SHA-512",
        auth={"username": "payprobe", "password": "kafka-s3cret"},
        **extra,
    )  # type: ignore[call-arg]


def test_kafka_adapter_is_accepted_and_is_its_own_type():
    store = ConnectionStore(":memory:")
    c = store.upsert("kafka-auth", _draft())
    assert c.adapter == "kafka"
    assert type_key("kafka", "") == "kafka"


def test_sasl_password_is_encrypted_on_disk_and_plain_via_api(tmp_path):
    f = tmp_path / "connections.json"
    box = SecretBox(key=SecretBox.generate_key())
    store = ConnectionStore(str(f), secret_box=box)
    store.upsert("kafka-auth", _draft())

    raw = json.loads(f.read_text())["connections"]["kafka_auth"]  # names are slugged
    assert raw["auth"]["password"].startswith("enc:v1:")
    assert raw["auth"]["username"] == "payprobe"  # not a secret
    assert "kafka-s3cret" not in f.read_text()

    assert ConnectionStore(str(f), secret_box=box).get("kafka_auth").auth["password"] == (
        "kafka-s3cret"
    )


def test_sasl_password_is_listed_masked_in_the_vault():
    store = ConnectionStore(":memory:")
    store.upsert("kafka-auth", _draft())
    refs = store.secret_refs()
    assert [(r["owner"], r["field"]) for r in refs] == [("kafka_auth", "auth.password")]
    assert refs[0]["fingerprint"] == fingerprint("kafka-s3cret")
    assert all("kafka-s3cret" not in str(v) for r in refs for v in r.values())


def test_step_catalog_offers_kafka_actions():
    from models.catalog import STEP_CATALOG

    kafka = next(t for t in STEP_CATALOG if t.target == "kafka")
    assert [a.name for a in kafka.actions] == ["request", "produce", "consume"]
    assert kafka.category == "Messaging"


def test_schema_registry_secrets_are_encrypted_decrypted_and_listed(tmp_path):
    """ADR-0016 decision 9: the two-level ``schema_registry.auth`` password and
    token follow the same rule as ``auth.password``; ``avro`` pins and the
    registry URL pass through untouched."""
    f = tmp_path / "connections.json"
    box = SecretBox(key=SecretBox.generate_key())
    store = ConnectionStore(str(f), secret_box=box)
    registry = {
        "url": "https://registry:8081",
        "auth": {"username": "svc", "password": "reg-s3cret", "token": "reg-t0ken"},
    }
    pins = {"value_subjects": {"pay.auth": "auth-v2"}}
    store.upsert("kafka-avro", _draft(codec="avro", schema_registry=registry, avro=pins))

    text = f.read_text()
    assert "reg-s3cret" not in text and "reg-t0ken" not in text
    raw = json.loads(text)["connections"]["kafka_avro"]
    assert raw["schema_registry"]["auth"]["password"].startswith("enc:v1:")
    assert raw["schema_registry"]["auth"]["username"] == "svc"
    assert raw["avro"] == pins

    got = ConnectionStore(str(f), secret_box=box).get("kafka_avro")
    assert got.model_dump()["schema_registry"] == registry  # what the orchestrator runs from
    fields = sorted(r["field"] for r in store.secret_refs() if r["owner"] == "kafka_avro")
    assert fields == [
        "auth.password",
        "schema_registry.auth.password",
        "schema_registry.auth.token",
    ]
