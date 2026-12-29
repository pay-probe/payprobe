"""Registry documents leave the API with their secrets masked (ADR-0021 phase 0
item 1, CLAUDE.md invariant 8).

Connections, environments and NATS servers hold credentials. A person, the
portal and the MCP server read them masked. A save that sends a mask back
keeps the stored secret. The clear document is served only on `/material/...`
to a platform service.

Every secret here is a made-up canary string.
"""
import json
import os
import time

os.environ["DATABASE_URL"] = ":memory:"

import pytest
from fastapi.testclient import TestClient

from api.main import app
from payprobe_common.crypto import MASK_PREFIX, mask_value

C_API_KEY = "canary-api-key-7f3a91"
C_PASSWORD = "canary-password-22c0de"
C_OVERRIDE = "canary-override-5b1e77"
C_UP_A = "canary-upstream-a-0a1b2c"
C_UP_B = "canary-upstream-b-3d4e5f"
C_ENV = "canary-env-secret-9988aa"
C_NATS = "canary-nats-token-4455bb"
C_ACTION = "canary-action-token-6c7d8e"
C_CONTRACT = "canary-contract-example-9f1e2d"
CANARIES = (C_API_KEY, C_PASSWORD, C_OVERRIDE, C_UP_A, C_UP_B, C_ENV, C_NATS, C_ACTION,
            C_CONTRACT)

CONNECTION = {
    "adapter": "http",
    "base_url": "http://acquirer.test:8443",
    "api_key": C_API_KEY,
    "auth": {"username": "probe", "password": C_PASSWORD},
    "upstreams": [{"host": "a.test", "password": C_UP_A}, {"host": "b.test", "password": C_UP_B}],
    "client_secret": "${secret.acq_client_secret}",
    "environment_overrides": {"uat": {"api_key": C_OVERRIDE}},
    # ADR-0022 phase 3: a named action, for the actions view of the connection
    "actions": {"authorize": {"method": "POST", "path": "/payments", "token": C_ACTION}},
}
ENVIRONMENT = {"name": "UAT", "adapters": {"acq": {"adapter": "http", "api_key": C_ENV}}}
NATS_SERVER = {"name": "Main", "servers": ["nats://nats.test:4222"], "auth": {"token": C_NATS}}


@pytest.fixture()
def client():
    with TestClient(app) as c:
        for kind in ("connections", "environments", "nats-servers"):
            for doc in c.get(f"/material/{kind}").json():
                c.delete(f"/{kind}/{doc.get('key') or doc.get('name')}")
        # ADR-0022: the connection belongs to a service, so the service routes
        # describe a connection that holds every canary.
        if c.get("/services/acquirer").status_code == 404:
            assert c.post("/services", json={"name": "acquirer"}).status_code == 201
        assert c.put("/connections/acq", json={**CONNECTION, "service": "acquirer"}).status_code == 200
        assert c.put("/environments/uat", json=ENVIRONMENT).status_code == 200
        assert c.put("/nats-servers/main", json=NATS_SERVER).status_code == 200
        yield c


def _clear(client, kind: str, name: str) -> dict:
    r = client.get(f"/material/{kind}/{name}")
    assert r.status_code == 200, r.text
    return r.json()


# -- the proof: a canary sweep over every GET route ------------------------------


def _routes(router, prefix: str = ""):
    """Every route of an app or router, with its full path. Newer FastAPI
    keeps an included router as one entry, so walk into it."""
    for route in router.routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _routes(inner, prefix + (getattr(inner, "prefix", "") or ""))
        elif hasattr(route, "path"):
            full = route.path if route.path.startswith(prefix) else prefix + route.path
            yield full, (getattr(route, "methods", None) or set())


def _get_paths() -> list[str]:
    """Every GET path of the app, with a stored name filled into `{name}`."""
    names = {"connections": "acq", "environments": "uat", "nats-servers": "main",
             "services": "acquirer"}
    paths = []
    for path, methods in _routes(app):
        if "GET" not in methods:
            continue
        if "{" in path:
            kind = path.replace("/material", "").strip("/").split("/")[0]
            if path.count("{") != 1 or kind not in names or "{name}" not in path:
                continue  # a route that reads another kind of record
            path = path.replace("{name}", names[kind])
        paths.append(path)
    return paths


def test_no_get_route_returns_a_secret_except_material(client):
    paths = _get_paths()
    assert "/connections" in paths and "/connections/acq" in paths
    assert "/environments/uat" in paths and "/nats-servers/main" in paths
    assert "/services" in paths and "/services/acquirer" in paths
    described = client.get("/services/acquirer").json()["interfaces"]
    assert [i["connection"] for i in described] == ["acq"]  # the view is not empty
    # ADR-0022 phase 2: the usage view of the same connection, with content
    assert "/connections/acq/usage" in paths
    # ADR-0022 phase 5: the impact view of the same service
    assert "/services/acquirer/impact" in paths
    # ADR-0022 phase 6: the registry as a file, with the same service in it
    assert "/export/services" in paths
    assert "acquirer" in [s["name"] for s in client.get("/export/services").json()["services"]]
    step = {"id": "s1", "kind": "action", "target": "http", "action": "send",
            "config": {"connection": "acq"}}
    made = client.post("/scenarios", json={"scenario": {"name": "uses acq", "steps": [step]}})
    assert made.status_code == 201, made.text
    assert client.get("/connections/acq/usage").json()["total"] >= 1
    # ADR-0022 phase 3: what a request to the connection can be, with content
    assert "/connections/acq/actions" in paths
    listed = client.get("/connections/acq/actions").json()["actions"]
    assert listed[0]["name"] == "authorize" and listed[0]["label"] == "POST /payments"
    # ADR-0022 phase 4: the contract of the connection. A secret-named example
    # and a credential typed into a server URL are in the upload; neither is
    # kept, so neither GET route can return them.
    assert "/contracts" in paths and "/connections/acq/contract" in paths
    contract = {
        "openapi": "3.0.3",
        "info": {"title": "Acquirer API", "version": "1"},
        "servers": [{"url": f"https://probe:{C_CONTRACT}@acquirer.test/v2"}],
        "paths": {"/payments": {"post": {
            "operationId": "authorize",
            "parameters": [{"name": "api_key", "in": "query", "required": True,
                            "example": C_CONTRACT}],
            "requestBody": {"content": {"application/json": {"schema": {
                "type": "object",
                "properties": {"amount": {"type": "integer"},
                               "password": {"type": "string", "example": C_CONTRACT}},
            }}}},
            "responses": {"201": {"description": "ok"}},
        }}},
        "components": {"securitySchemes": {"k": {"type": "apiKey", "x-token": C_CONTRACT}}},
    }
    put = client.put("/connections/acq/contract", content=json.dumps(contract))
    assert put.status_code == 200 and C_CONTRACT not in put.text, put.text
    shown = client.get("/connections/acq/contract").json()
    assert shown["operation_count"] == 1 and shown["server_paths"] == ["/v2"]
    assert shown["operations"][0]["action"] == "authorize"  # compared with the connection
    own = client.get("/connections/acq/actions").json()["actions"][0]
    assert own["sample"] == {"api_key": "", "amount": 0, "password": ""}
    leaks, served = [], 0
    for path in paths:
        r = client.get(path)
        if r.status_code != 200:
            continue
        served += 1
        hit = [c for c in CANARIES if c in r.text]
        if hit and not path.startswith("/material/"):
            leaks.append((path, hit))
    assert served > 20, served
    assert not leaks, leaks


def test_the_migration_dry_runs_quote_no_secret(client):
    # found by the sweep above on 2026-12-26: these plans quote stored values
    for path in ("/admin/migrate/connection-overrides", "/admin/migrate/slim-environments",
                 "/admin/migrate/seed-default-connections"):
        r = client.post(path)  # apply=false: a dry run
        assert r.status_code == 200, path
        assert not [c for c in CANARIES if c in r.text], path


def test_material_routes_serve_the_clear_document(client):
    assert _clear(client, "connections", "acq")["api_key"] == C_API_KEY
    assert _clear(client, "environments", "uat")["adapters"]["acq"]["api_key"] == C_ENV
    assert _clear(client, "nats-servers", "main")["auth"]["token"] == C_NATS
    assert any(C_API_KEY in str(d) for d in client.get("/material/connections").json())


def test_a_masked_read_still_describes_the_document(client):
    doc = client.get("/connections/acq").json()
    assert doc["base_url"] == "http://acquirer.test:8443"
    assert doc["auth"]["username"] == "probe"
    assert doc["api_key"] == mask_value(C_API_KEY)
    assert doc["auth"]["password"] == mask_value(C_PASSWORD)
    assert doc["environment_overrides"]["uat"]["api_key"] == mask_value(C_OVERRIDE)
    # a reference names where a secret lives; it is shown as it is
    assert doc["client_secret"] == "${secret.acq_client_secret}"


def test_a_save_answers_with_the_masked_document(client):
    for path, body in (("/connections/acq", CONNECTION), ("/environments/uat", ENVIRONMENT),
                       ("/nats-servers/main", NATS_SERVER)):
        r = client.put(path, json=body)
        assert r.status_code == 200
        assert not [c for c in CANARIES if c in r.text], path


# -- saving a document that carries masks ----------------------------------------


def test_saving_the_masked_document_back_keeps_every_secret(client):
    masked = client.get("/connections/acq").json()
    masked.pop("name")
    masked["base_url"] = "http://acquirer.test:9443"  # an ordinary edit
    assert client.put("/connections/acq", json=masked).status_code == 200

    stored = _clear(client, "connections", "acq")
    assert stored["base_url"] == "http://acquirer.test:9443"
    assert stored["api_key"] == C_API_KEY
    assert stored["auth"]["password"] == C_PASSWORD
    assert stored["environment_overrides"]["uat"]["api_key"] == C_OVERRIDE
    assert [u["password"] for u in stored["upstreams"]] == [C_UP_A, C_UP_B]


def test_one_secret_changed_and_the_others_kept(client):
    masked = client.get("/connections/acq").json()
    masked.pop("name")
    masked["api_key"] = "a-new-key"
    assert client.put("/connections/acq", json=masked).status_code == 200
    stored = _clear(client, "connections", "acq")
    assert stored["api_key"] == "a-new-key"
    assert stored["auth"]["password"] == C_PASSWORD


def test_a_reordered_list_keeps_each_secret_with_its_row(client):
    masked = client.get("/connections/acq").json()
    masked.pop("name")
    masked["upstreams"].reverse()
    assert client.put("/connections/acq", json=masked).status_code == 200
    stored = _clear(client, "connections", "acq")
    assert [(u["host"], u["password"]) for u in stored["upstreams"]] == [
        ("b.test", C_UP_B), ("a.test", C_UP_A)]


def test_a_mask_with_nothing_stored_behind_it_is_refused(client):
    body = {"adapter": "http", "base_url": "http://x.test", "api_key": MASK_PREFIX + "deadbeef"}
    r = client.put("/connections/fresh", json=body)
    assert r.status_code == 400
    assert "api_key" in r.json()["detail"]
    assert client.get("/connections/fresh").status_code == 404  # nothing was saved


def test_the_agent_spelling_of_a_mask_is_refused_too(client):
    body = {"adapter": "http", "base_url": "http://x.test", "api_key": "<secret:deadbeef>"}
    assert client.put("/connections/fresh", json=body).status_code == 400


def test_a_copy_under_a_new_name_carries_the_secrets(client):
    # the portal's Duplicate: read masked, save under another name
    masked = client.get("/connections/acq").json()
    masked.pop("name")
    assert client.put("/connections/acq_copy", json=masked).status_code == 200
    copy = _clear(client, "connections", "acq_copy")
    assert copy["api_key"] == C_API_KEY and copy["auth"]["password"] == C_PASSWORD


def test_a_rename_that_writes_first_and_deletes_last_loses_nothing(client):
    masked = client.get("/connections/acq").json()
    masked.pop("name")
    assert client.put("/connections/acquirer", json=masked).status_code == 200
    assert client.delete("/connections/acq").status_code == 204
    assert _clear(client, "connections", "acquirer")["api_key"] == C_API_KEY


def test_an_environment_round_trip_and_a_block_copied_from_a_connection(client):
    masked = client.get("/environments/uat").json()
    masked.pop("key")
    # the Environments page builds an adapter block from a (masked) connection
    masked["adapters"]["acq2"] = {"adapter": "http", "api_key": mask_value(C_API_KEY)}
    assert client.put("/environments/uat", json=masked).status_code == 200
    stored = _clear(client, "environments", "uat")
    assert stored["adapters"]["acq"]["api_key"] == C_ENV
    assert stored["adapters"]["acq2"]["api_key"] == C_API_KEY

    r = client.put("/environments/other",
                   json={"name": "o", "adapters": {"x": {"password": MASK_PREFIX + "00000000"}}})
    assert r.status_code == 400


def test_a_nats_server_round_trip(client):
    masked = client.get("/nats-servers/main").json()
    assert masked["auth"]["token"] == mask_value(C_NATS)
    masked.pop("key")
    masked["description"] = "edited"
    assert client.put("/nats-servers/main", json=masked).status_code == 200
    assert _clear(client, "nats-servers", "main")["auth"]["token"] == C_NATS


# -- who may read material --------------------------------------------------------


@pytest.mark.parametrize("claims,status", [
    ({"sub": "alice", "roles": ["admin"]}, 403),                       # a person
    ({"sub": "mcp-server", "svc": "mcp-server"}, 403),                 # the MCP server
    ({"sub": "agent-hub", "svc": "agent-hub"}, 403),                   # any other service
    ({"sub": "orchestrator", "svc": "orchestrator"}, 200),
    ({"sub": "payprobe-assistant", "svc": "payprobe-assistant"}, 200),
    ({"sub": "alice", "roles": ["operator"], "act": {"agent": "config"}}, 200),
], ids=["user", "svc-mcp", "svc-agent-hub", "svc-orchestrator", "svc-assistant", "on-behalf-of"])
def test_material_by_credential_kind(client, monkeypatch, claims, status):
    pyjwt = pytest.importorskip("jwt")
    monkeypatch.setenv("AUTH_JWT_SECRET", "s3cret-for-this-test-only-32-bytes!")
    now = int(time.time())
    token = pyjwt.encode({**claims, "iat": now, "exp": now + 60},
                         "s3cret-for-this-test-only-32-bytes!", algorithm="HS256")
    auth = {"Authorization": f"Bearer {token}"}
    for path in ("/material/connections", "/material/connections/acq",
                 "/material/environments/uat", "/material/nats-servers/main"):
        assert client.get(path, headers=auth).status_code == status, path
    # the masked read works for every one of them
    r = client.get("/connections/acq", headers=auth)
    assert r.status_code == 200 and C_API_KEY not in r.text


def test_material_with_the_static_bearer(client, monkeypatch):
    monkeypatch.setenv("API_TOKEN", "static-token-for-this-test")
    auth = {"Authorization": "Bearer static-token-for-this-test"}
    assert client.get("/material/connections/acq", headers=auth).status_code == 200


# -- a mask is not a way to read a secret (review, 2026-12-26) -------------------


def test_a_mask_under_a_field_that_is_not_secret_is_refused(client):
    """A mask resolves only where the read would mask it again. Otherwise a
    writer could park a stored secret in ``description`` and read it back."""
    masked = client.get("/connections/acq").json()
    masked.pop("name")
    masked["description"] = masked["api_key"]
    resp = client.put("/connections/acq", json=masked)
    assert resp.status_code == 400 and "description" in resp.text
    assert C_API_KEY not in client.get("/connections/acq").text
    assert _clear(client, "connections", "acq")["api_key"] == C_API_KEY

    moved = client.get("/connections/acq").json()
    moved.pop("name")
    moved["base_url"] = "http://elsewhere.test/?k=" + moved["api_key"]  # not a whole mask
    assert client.put("/connections/acq_b", json=moved).status_code == 200
    assert C_API_KEY not in client.get("/connections/acq_b").text


def test_an_environment_and_a_nats_server_refuse_a_mask_in_a_plain_field(client):
    env = client.get("/environments/uat").json()
    secret_mask = mask_value(C_PASSWORD)
    env.pop("name", None)
    env["description"] = secret_mask
    assert client.put("/environments/uat", json=env).status_code == 400

    nats = client.get("/nats-servers").json()[0]
    name = nats.pop("name")
    nats["url"] = mask_value(C_PASSWORD)
    assert client.put(f"/nats-servers/{name}", json=nats).status_code == 400


def test_two_stored_secrets_with_one_fingerprint_are_never_guessed():
    from payprobe_common.crypto import fingerprint, unmask_doc

    fp = fingerprint("a")
    doc, unresolved = unmask_doc({"password": f"{MASK_PREFIX}{fp}"}, {fp: {"a", "b"}})
    assert unresolved == ["password"] and doc["password"] == f"{MASK_PREFIX}{fp}"


def test_unmask_resolves_exactly_where_mask_doc_masks():
    from payprobe_common.crypto import mask_doc, secret_index, unmask_doc

    stored = {"password": "p1", "mac": {"key": "k1"}, "upstreams": [{"token": "t1"}],
              "credentials": ["c1"], "note": "n"}
    index = secret_index(stored)
    assert unmask_doc(mask_doc(stored), index) == (stored, [])
    # the same masks one level off: under names that are not secret
    probe = {"note": mask_value("p1"), "key": mask_value("k1"),
             "upstreams": [{"host": mask_value("t1")}], "tags": [mask_value("c1")]}
    doc, unresolved = unmask_doc(probe, index)
    assert doc == probe
    assert sorted(unresolved) == ["key", "note", "tags[0]", "upstreams[0].host"]
