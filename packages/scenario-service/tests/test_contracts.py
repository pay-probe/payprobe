"""Contracts fill the collection (ADR-0022, phase 4, Decisions 32 to 41).

A contract is an uploaded OpenAPI 3 document of an ``http`` connection. The
registry keeps what it read. Adding an operation writes the named action the
connection lacks and creates a request. These tests hold each decision.
"""
from __future__ import annotations

import json
import os
import time

os.environ["DATABASE_URL"] = ":memory:"

import pytest
import yaml
from fastapi.testclient import TestClient
from payprobe_common.http_actions import query_and_body, resolve_action, template_key

from api import contract_openapi, contract_routes
from api.contract_openapi import ContractError, load_document, parse_openapi
from api.contract_store import FORMAT, ContractStore, changes
from api.contract_view import compare
from api.main import app

SECRET_EXAMPLE = "example-password-41c7aa"

ORDERS = {
    "openapi": "3.0.3",
    "info": {"title": "Orders API", "version": "1.4.0"},
    "servers": [{"url": "https://orders.internal.test/v1"}, {"url": "/v1"}],
    "paths": {
        "/orders": {
            "get": {
                "operationId": "listOrders",
                "summary": "List orders",
                "tags": ["orders"],
                "parameters": [
                    {"name": "status", "in": "query", "schema": {"type": "string"}},
                    {"name": "limit", "in": "query", "required": True,
                     "schema": {"type": "integer", "default": 20}},
                ],
                "responses": {"200": {"description": "ok"}},
            },
            "post": {
                "operationId": "createOrder",
                "summary": "Create an order",
                "tags": ["orders"],
                "requestBody": {
                    "content": {
                        "application/json": {"schema": {"$ref": "#/components/schemas/Order"}}
                    }
                },
                "responses": {"201": {"description": "created"}, "400": {"description": "bad"}},
            },
        },
        "/orders/{orderId}": {
            "parameters": [
                {"name": "orderId", "in": "path", "required": True,
                 "schema": {"type": "string"}, "example": "ord_1"}
            ],
            "get": {
                "operationId": "getOrder",
                "summary": "Read one order",
                "responses": {"200": {"description": "ok"}, "404": {"description": "none"}},
            },
            "put": {
                "operationId": "updateOrder",
                "parameters": [{"name": "dry_run", "in": "query", "schema": {"type": "boolean"}}],
                "requestBody": {
                    "content": {
                        "application/json": {"schema": {"$ref": "#/components/schemas/Order"}}
                    }
                },
                "responses": {"200": {"description": "ok"}},
            },
            "delete": {"responses": {"204": {"description": "gone"}}},
        },
        "/login": {
            "post": {
                "operationId": "log in",  # not a usable action name
                "requestBody": {
                    "content": {
                        "application/x-www-form-urlencoded": {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "username": {"type": "string", "example": "tester"},
                                    "password": {"type": "string", "example": SECRET_EXAMPLE},
                                },
                            }
                        }
                    }
                },
                "responses": {"default": {"description": "any"}},
            }
        },
        "/files/{file.id}": {"get": {"responses": {"200": {"description": "ok"}}}},
        "/upload": {
            "post": {
                "requestBody": {"content": {"multipart/form-data": {"schema": {"type": "object"}}}},
                "responses": {"200": {"description": "ok"}},
            }
        },
    },
    "components": {
        "schemas": {
            "Order": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "readOnly": True},
                    "amount": {"type": "integer", "example": 1500},
                    "currency": {"type": "string", "enum": ["GEL", "USD"]},
                    "note": {"type": "string"},
                    "customer": {"$ref": "#/components/schemas/Customer"},
                },
            },
            "Customer": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "api_key": {"type": "string", "example": SECRET_EXAMPLE},
                },
            },
        },
        "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
    },
}

HTTP = {"adapter": "http", "base_url": "http://orders.test:8080/v1", "api_key": "k-123456"}


def ops(parsed: dict) -> dict[str, dict]:
    return {o["id"]: o for o in parsed["operations"]}


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def conn(client, name: str, **doc) -> dict:
    r = client.put(f"/connections/{name}", json=doc)
    assert r.status_code == 200, r.text
    return r.json()


def upload(client, name: str, document=ORDERS, **params):
    body = document if isinstance(document, (bytes, str)) else json.dumps(document)
    return client.put(f"/connections/{name}/contract", content=body, params=params)


def view(client, name: str) -> dict:
    r = client.get(f"/connections/{name}/contract")
    assert r.status_code == 200, r.text
    return r.json()


def by_id(contract: dict) -> dict[str, dict]:
    return {o["id"]: o for o in contract["operations"]}


def add(client, name: str, **body):
    return client.post(f"/connections/{name}/contract/requests", json=body)


def material(client, name: str) -> dict:
    r = client.get(f"/material/connections/{name}")
    assert r.status_code == 200, r.text
    return r.json()


# -- Decision 38: one rule for what an action sends --------------------------------


def test_a_template_is_compared_without_its_parameter_names():
    assert template_key("get", "/orders/${request.id}?expand=1") == "GET /orders/{}"
    assert template_key("GET", "/orders/{orderId}/") == "GET /orders/{}"
    assert template_key("GET", "orders") == "GET /orders"
    assert template_key("GET", "/") == "GET /" == template_key("GET", "")
    assert template_key("GET", "/orders") != template_key("POST", "/orders")


def test_an_action_resolves_as_the_adapter_sends_it():
    actions = {"get_order": {"method": "get", "path": "/orders/${request.id}"}, "ping": {}}
    assert resolve_action(actions, "get_order", True)[1:] == ("GET", "/orders/${request.id}")
    assert resolve_action(actions, "ping", False)[1:] == ("GET", "/")
    assert resolve_action(actions, "ping", True)[1:] == ("POST", "/")
    assert resolve_action(actions, "/health", False)[1:] == ("GET", "/health")
    assert resolve_action(None, "unknown", True)[1:] == ("POST", "/")


def test_a_payload_is_split_only_when_the_action_asks():
    payload = {"id": "o1", "status": "paid", "note": "x", "limit": None}
    assert query_and_body({}, payload) == ([], payload)
    query, body = query_and_body({"query": ["status", "limit"], "body_omit": ["id", "status"]}, payload)
    assert query == [("status", "paid")]
    assert body == {"note": "x", "limit": None}
    assert query_and_body({"query": ["a"]}, "raw text") == ([], "raw text")


# -- Decision 34: what is read, and what is refused --------------------------------


def test_json_and_yaml_give_the_same_contract():
    from_json = parse_openapi(load_document(json.dumps(ORDERS).encode()))
    from_yaml = parse_openapi(load_document(yaml.safe_dump(ORDERS).encode()))
    assert from_json == from_yaml
    assert from_json["title"] == "Orders API" and from_json["version"] == "1.4.0"
    assert from_json["kind"] == "openapi" and from_json["openapi"] == "3.0.3"
    assert len(from_json["operations"]) == 8


@pytest.mark.parametrize("raw, words", [
    (b"", "empty"),
    (b"   \n", "empty"),
    (b"\xff\xfe\x00", "UTF-8"),
    (b"{not json", "not valid JSON"),
    (b"a: [1, 2\nb: }", "not valid YAML"),
    (b"- a\n- b\n", "not an object"),
    (json.dumps({"swagger": "2.0", "paths": {}}).encode(), "Swagger 2"),
    (json.dumps({"info": {}, "paths": {"/a": {"get": {}}}}).encode(), "openapi: 3.x"),
    (json.dumps({"openapi": "3.0.0"}).encode(), "no paths"),
    (json.dumps({"openapi": "3.0.0", "paths": {"/a": {"x-note": 1}}}).encode(), "no operation"),
])
def test_a_document_that_is_not_a_contract_is_refused_with_the_reason(raw, words):
    with pytest.raises(ContractError, match=words):
        parse_openapi(load_document(raw))


def test_a_document_past_the_bound_is_refused():
    with pytest.raises(ContractError, match="larger than"):
        load_document(b" " * (contract_openapi.MAX_BYTES + 1))


def test_more_operations_than_the_bound_is_refused(monkeypatch):
    monkeypatch.setattr(contract_openapi, "MAX_OPERATIONS", 3)
    with pytest.raises(ContractError, match="more than 3 operations"):
        parse_openapi(ORDERS)


def test_only_a_local_reference_is_followed():
    doc = {
        "openapi": "3.1.0",
        "paths": {
            "/a": {"post": {"requestBody": {"content": {"application/json": {"schema": {
                "type": "object",
                "properties": {
                    "outside": {"$ref": "https://schemas.test/order.json#/Order"},
                    "file": {"$ref": "./order.yaml"},
                    "missing": {"$ref": "#/components/schemas/Nothing"},
                    "loop": {"$ref": "#/components/schemas/Loop"},
                    "tree": {"$ref": "#/components/schemas/Tree"},
                },
            }}}}}},
        },
        "components": {"schemas": {
            "Loop": {"$ref": "#/components/schemas/Loop"},
            "Tree": {"type": "object", "properties": {
                "value": {"type": ["integer", "null"]},
                "child": {"$ref": "#/components/schemas/Tree"},
            }},
        }},
    }
    payload = parse_openapi(doc)["operations"][0]["payload"]
    assert payload["outside"] is None and payload["file"] is None
    assert payload["missing"] is None and payload["loop"] is None
    depth, node = 0, payload["tree"]
    while isinstance(node, dict) and "child" in node:
        depth, node = depth + 1, node["child"]
    assert 1 <= depth <= contract_openapi.MAX_SAMPLE_DEPTH  # a recursive schema ends


def test_a_document_built_to_expand_is_read_within_its_bounds():
    """YAML aliases nested nine deep stand for 10**9 leaves when expanded."""
    lines = ["a0: &a0 {type: string, example: x}"]
    for i in range(1, 10):
        props = ", ".join(f"p{j}: *a{i - 1}" for j in range(10))
        lines.append(f"a{i}: &a{i} {{type: object, properties: {{{props}}}}}")
    lines += [
        "openapi: 3.0.0",
        "paths:",
        "  /bomb:",
        "    post:",
        "      requestBody:",
        "        content:",
        "          application/json:",
        "            schema: *a9",
        "      responses: {'200': {description: ok}}",
    ]
    started = time.perf_counter()
    parsed = parse_openapi(load_document("\n".join(lines).encode()))
    assert time.perf_counter() - started < 2.0
    assert len(json.dumps(parsed)) < 50_000


# -- Decision 35: naming and mapping -----------------------------------------------


def test_an_operation_proposes_an_action_the_adapter_can_send():
    found = ops(parse_openapi(ORDERS))
    get = found["GET /orders/{orderId}"]
    assert get["name"] == "getOrder"
    assert get["action"] == {"method": "GET", "path": "/orders/${request.orderId}"}
    assert get["payload"] == {"orderId": "ord_1"}
    assert get["status"] == 200 and get["responses"] == ["200", "404"]

    listed = found["GET /orders"]
    assert listed["action"] == {"method": "GET", "path": "/orders", "query": ["status", "limit"]}
    assert listed["payload"] == {"limit": 20}  # the required one; the optional is offered, not sent
    assert {p["name"]: (p["location"], p["required"]) for p in listed["params"]} == {
        "status": ("query", False), "limit": ("query", True)}

    put = found["PUT /orders/{orderId}"]
    assert put["action"] == {
        "method": "PUT", "path": "/orders/${request.orderId}",
        "query": ["dry_run"], "body_omit": ["orderId", "dry_run"],
    }
    assert put["payload"]["orderId"] == "ord_1" and put["payload"]["amount"] == 1500
    assert put["payload"]["currency"] == "GEL"
    assert "id" not in put["payload"]  # readOnly: the server sets it

    delete = found["DELETE /orders/{orderId}"]
    assert delete["name"] == "delete_orders_orderId" and delete["status"] == 204
    assert delete["action"]["body_omit"] == ["orderId"]


def test_a_name_that_cannot_be_an_action_name_is_derived_and_kept_unique():
    doc = {"openapi": "3.0.0", "paths": {
        "/a": {"get": {"operationId": "same"}, "post": {"operationId": "same"}},
        "/": {"get": {"operationId": "has space"}},
    }}
    names = {o["id"]: o["name"] for o in parse_openapi(doc)["operations"]}
    assert names == {"GET /a": "same", "POST /a": "same_2", "GET /": "get_root"}


def test_a_body_that_is_not_json_is_named_as_a_limit():
    found = ops(parse_openapi(ORDERS))
    login = found["POST /login"]
    assert login["name"] == "post_login" and login["body"] == "form"
    assert login["action"]["content_type"] == "form" and login["status"] is None
    upload_op = found["POST /upload"]
    assert upload_op["body"] == "other" and "multipart/form-data" in upload_op["issue"]
    assert upload_op["offered"] is True and upload_op["payload"] == {}
    listing = {"openapi": "3.0.0", "paths": {"/bulk": {"post": {"requestBody": {"content": {
        "application/json": {"schema": {"type": "array", "items": {"type": "string"}}}}}}}}}
    bulk = parse_openapi(listing)["operations"][0]
    assert "not a JSON object" in bulk["issue"] and bulk["payload"] == {}


def test_a_path_parameter_that_cannot_be_referenced_is_not_offered():
    op = ops(parse_openapi(ORDERS))["GET /files/{file.id}"]
    assert op["offered"] is False and "file.id" in op["issue"]


# -- Decision 41: what a contract may hold -----------------------------------------


def test_a_sample_under_a_secret_named_key_is_emptied():
    parsed = parse_openapi(ORDERS)
    found = ops(parsed)
    assert found["POST /login"]["payload"] == {"username": "tester", "password": ""}
    assert found["POST /orders"]["payload"]["customer"] == {"name": "", "api_key": ""}
    text = json.dumps(parsed)
    assert SECRET_EXAMPLE not in text
    assert "orders.internal.test" not in text and "securitySchemes" not in text
    assert parsed["server_paths"] == ["/v1"]


# -- Decision 33: the store --------------------------------------------------------


def test_the_store_keeps_what_was_read_and_survives_a_restart(tmp_path):
    path = str(tmp_path / "contracts.json")
    store = ContractStore(path)
    raw = json.dumps(ORDERS).encode()
    stored, previous = store.put("orders", parse_openapi(ORDERS), raw,
                                 file_name="orders.json", uploaded_by="tester")
    assert previous is None and stored["size"] == len(raw) and len(stored["sha256"]) == 64
    assert stored["uploaded_by"] == "tester" and stored["file_name"] == "orders.json"
    on_disk = json.loads((tmp_path / "contracts.json").read_text())
    assert on_disk["format"] == FORMAT and list(on_disk["contracts"]) == ["orders"]
    assert SECRET_EXAMPLE not in (tmp_path / "contracts.json").read_text()

    again = ContractStore(path)
    assert again.get("orders")["title"] == "Orders API" and again.connections() == ["orders"]
    again.delete("orders")
    assert ContractStore(path).get("orders") is None
    with pytest.raises(KeyError):
        again.delete("orders")


def test_a_file_from_a_newer_release_is_refused_and_not_overwritten(tmp_path):
    path = tmp_path / "contracts.json"
    path.write_text(json.dumps({"format": FORMAT + 1, "contracts": {"x": {}}}))
    with pytest.raises(RuntimeError, match="newer release"):
        ContractStore(str(path))
    path.write_text("{broken")
    with pytest.raises(RuntimeError, match="cannot be read"):
        ContractStore(str(path))
    assert path.read_text() == "{broken"


def test_a_second_upload_is_compared_with_the_first():
    first = parse_openapi(ORDERS)
    doc = json.loads(json.dumps(ORDERS))
    del doc["paths"]["/upload"]
    doc["paths"]["/refunds"] = {"post": {"responses": {"201": {"description": "ok"}}}}
    doc["paths"]["/orders"]["get"]["parameters"].append(
        {"name": "page", "in": "query", "schema": {"type": "integer"}})
    doc["paths"]["/orders"]["post"]["summary"] = "A new summary changes nothing a caller sends"
    diff = changes(first, parse_openapi(doc))
    assert diff == {"added": ["POST /refunds"], "removed": ["POST /upload"],
                    "changed": ["GET /orders"]}
    assert changes(None, first)["added"] == sorted(ops(first))


# -- Decision 34: the upload route -------------------------------------------------


def test_a_fresh_installation_has_no_contract(client):
    assert client.get("/contracts").json() == {"contracts": []}


def test_upload_is_for_a_registered_http_connection(client):
    assert upload(client, "nowhere").status_code == 404
    conn(client, "sw_auth", adapter="tcp", host="sw.test", port=7000)
    r = upload(client, "sw_auth")
    assert r.status_code == 400 and "tcp/iso8583" in r.json()["detail"]
    assert client.get("/connections/sw_auth/contract").status_code == 404


def test_an_upload_past_two_mebibytes_is_a_413(client):
    conn(client, "orders", **HTTP)
    r = upload(client, "orders", b"{" + b" " * contract_openapi.MAX_BYTES + b"}")
    assert r.status_code == 413


def test_a_contract_larger_than_the_request_limit_of_the_service_is_read(client):
    """The service holds every request to ``MAX_BODY_BYTES`` (1 MiB). A
    contract upload has its own bound, and only that route has it."""
    from api import main

    conn(client, "orders", **HTTP)
    big = json.loads(json.dumps(ORDERS))
    big["info"]["description"] = "x" * (main.MAX_BODY_BYTES + 400_000)
    body = json.dumps(big)
    assert main.MAX_BODY_BYTES < len(body) < contract_openapi.MAX_BYTES
    r = upload(client, "orders", body)
    assert r.status_code == 200, r.text
    assert r.json()["size"] == len(body)
    # the same bytes on any other route are refused by the service's limit
    r = client.put("/connections/other", content=body)
    assert r.status_code == 413 and str(main.MAX_BODY_BYTES) in r.json()["detail"]
    r = client.post("/connections/orders/contract/requests", content=body)
    assert r.status_code == 413
    assert main._body_limit("PUT", "/connections/a/contract") == contract_openapi.MAX_BYTES
    assert main._body_limit("POST", "/connections/a/contract") == main.MAX_BODY_BYTES
    assert main._body_limit("PUT", "/connections/a/b/contract") == main.MAX_BODY_BYTES


def test_the_bound_holds_for_a_body_that_names_no_length(client):
    """A chunked upload carries no Content-Length: the route counts what it
    reads and stops."""
    conn(client, "orders", **HTTP)

    def chunks():
        yield b"{"
        for _ in range(contract_openapi.MAX_BYTES // 65536 + 2):
            yield b" " * 65536
        yield b"}"

    r = client.put("/connections/orders/contract", content=chunks())
    assert r.status_code == 413 and str(contract_openapi.MAX_BYTES) in r.json()["detail"]
    assert client.get("/connections/orders/contract").status_code == 404
    assert client.get("/connections/orders/contract").status_code == 404


def test_an_unreadable_upload_is_a_400_that_says_why(client):
    conn(client, "orders", **HTTP)
    r = upload(client, "orders", {"swagger": "2.0", "paths": {}})
    assert r.status_code == 400
    assert r.json()["detail"].startswith("The contract was not read: this is a Swagger 2")
    assert client.get("/connections/orders/contract").status_code == 404


def test_an_upload_answers_the_contract_and_what_changed(client):
    conn(client, "orders", **HTTP)
    r = upload(client, "orders", yaml.safe_dump(ORDERS), file_name="orders.yaml")
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["title"] == "Orders API" and first["file_name"] == "orders.yaml"
    assert first["operation_count"] == 8 and first["covered"] == 0 and first["orphan"] is False
    assert first["server_paths"] == ["/v1"] and first["uploaded_by"]
    assert first["changes"]["replaced"] is False and first["changes"]["added_count"] == 8
    assert all(o["state"] == "none" and o["action"] is None for o in first["operations"])
    assert "payload" not in first["operations"][0]  # the sample is the actions route's
    assert SECRET_EXAMPLE not in r.text and "orders.internal.test" not in r.text

    doc = json.loads(json.dumps(ORDERS))
    del doc["paths"]["/login"]
    second = upload(client, "orders", doc).json()
    assert second["changes"] == {
        "added": [], "removed": ["POST /login"], "changed": [],
        "added_count": 0, "removed_count": 1, "changed_count": 0, "replaced": True,
    }
    assert second["operation_count"] == 7 and second["file_name"] == ""
    assert [c["connection"] for c in client.get("/contracts").json()["contracts"]] == ["orders"]


# -- Decision 36: adding operations ------------------------------------------------


def test_adding_an_operation_writes_the_action_and_creates_the_request(client):
    conn(client, "orders", **HTTP)
    upload(client, "orders")
    r = add(client, "orders", operations=["PUT /orders/{orderId}"])
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["actions_added"] == ["updateOrder"]
    assert len(out["requests_created"]) == 1 and out["existing"] == 0 and out["remaining"] == 0
    created = out["requests_created"][0]
    assert created["operation"] == "PUT /orders/{orderId}"

    stored = material(client, "orders")
    assert stored["actions"] == {"updateOrder": {
        "method": "PUT", "path": "/orders/${request.orderId}",
        "query": ["dry_run"], "body_omit": ["orderId", "dry_run"],
    }}
    assert stored["api_key"] == "k-123456"  # the secret was not written over by a mask
    assert stored["base_url"] == HTTP["base_url"]

    scenario = client.get(f"/scenarios/{created['id']}").json()
    assert scenario["test_class"] == "component" and len(scenario["steps"]) == 1
    step = scenario["steps"][0]
    assert step["target"] == "http" and step["action"] == "updateOrder"
    assert step["config"]["connection"] == "orders"
    assert step["payload"]["orderId"] == "ord_1" and step["payload"]["amount"] == 1500
    assert step["assertions"] == [{"field": "status_code", "operator": "eq", "expected": 200}]

    op = by_id(view(client, "orders"))["PUT /orders/{orderId}"]
    assert op["state"] == "request" and op["action"] == "updateOrder"
    assert op["requests"] == [{"id": created["id"], "name": scenario["name"]}]


def test_adding_twice_changes_nothing(client):
    conn(client, "orders", **HTTP)
    upload(client, "orders")
    add(client, "orders", operations=["GET /orders", "POST /orders"])
    before = (material(client, "orders")["actions"], len(client.get("/scenarios").json()))
    again = add(client, "orders", operations=["GET /orders", "POST /orders"]).json()
    assert again["actions_added"] == [] and again["requests_created"] == []
    assert again["existing"] == 2
    assert (material(client, "orders")["actions"], len(client.get("/scenarios").json())) == before


def test_an_action_the_connection_already_holds_is_reused(client):
    conn(client, "orders", **HTTP, actions={
        "authorize": {"method": "POST", "path": "/orders"},              # same call, another name
        "getOrder": {"method": "GET", "path": "/health"},                 # same name, another call
    })
    upload(client, "orders")
    out = add(client, "orders",
              operations=["POST /orders", "GET /orders/{orderId}"]).json()
    assert out["actions_added"] == ["getOrder_2"]
    actions = material(client, "orders")["actions"]
    assert actions["authorize"] == {"method": "POST", "path": "/orders"}
    assert actions["getOrder"] == {"method": "GET", "path": "/health"}
    assert actions["getOrder_2"]["path"] == "/orders/${request.orderId}"
    found = by_id(view(client, "orders"))
    assert found["POST /orders"]["action"] == "authorize"
    assert found["GET /orders/{orderId}"]["action"] == "getOrder_2"
    steps = {client.get(f"/scenarios/{c['id']}").json()["steps"][0]["action"]
             for c in out["requests_created"]}
    assert steps == {"authorize", "getOrder_2"}
    assert view(client, "orders")["unmatched_actions"] == [
        {"name": "getOrder", "label": "GET /health", "steps": 0}]


def test_all_adds_every_offered_operation_in_bounded_calls(client, monkeypatch):
    monkeypatch.setattr(contract_routes, "MAX_CREATED", 5)
    conn(client, "orders", **HTTP)
    upload(client, "orders")
    first = add(client, "orders", all=True).json()
    assert len(first["requests_created"]) == 5 and first["remaining"] == 2
    assert len(first["actions_added"]) == 7  # every action in the first call
    assert first["skipped"] == [{
        "operation": "GET /files/{file.id}",
        "reason": by_id(view(client, "orders"))["GET /files/{file.id}"]["issue"],
    }]
    second = add(client, "orders", all=True).json()
    assert len(second["requests_created"]) == 2 and second["remaining"] == 0
    assert second["existing"] == 5 and second["actions_added"] == []
    contract = view(client, "orders")
    assert contract["covered"] == 7 and contract["with_request"] == 7
    assert contract["operation_count"] == 8


def test_what_cannot_be_added_is_refused_by_name(client):
    conn(client, "orders", **HTTP)
    assert add(client, "orders", all=True).status_code == 404  # no contract yet
    upload(client, "orders")
    assert add(client, "orders").status_code == 400
    r = add(client, "orders", operations=["GET /nothing"])
    assert r.status_code == 400 and r.json()["detail"]["operations"] == ["GET /nothing"]
    assert add(client, "orders", operations=["GET /orders"], project_id="no-such").status_code == 404
    assert add(client, "nowhere", all=True).status_code == 404
    # a refusal wrote nothing: no action on the connection, no request
    assert "actions" not in material(client, "orders")
    assert all(s["name"] != "List orders" for s in client.get("/scenarios").json())


def test_an_action_that_was_lost_is_written_again_without_a_second_request(client):
    conn(client, "orders", **HTTP)
    upload(client, "orders")
    created = add(client, "orders", operations=["GET /orders/{orderId}"]).json()
    assert view(client, "orders")["lost_actions"] == []
    conn(client, "orders", **HTTP)  # a save from a stale editor: no actions
    assert "actions" not in material(client, "orders")
    seen = view(client, "orders")
    assert by_id(seen)["GET /orders/{orderId}"]["state"] == "none"
    # the view says so: the request now names an action the connection does
    # not hold, what the adapter would send for it, and which operation
    # writes it again
    request_id = created["requests_created"][0]["id"]
    assert seen["lost_actions"] == [{
        "name": "getOrder", "sends": "POST /", "steps": 1,
        "requests": [{"id": request_id, "name": created["requests_created"][0]["name"]}],
        "operation": "GET /orders/{orderId}",
    }]
    again = add(client, "orders", operations=["GET /orders/{orderId}"]).json()
    assert again["actions_added"] == ["getOrder"] and again["requests_created"] == []
    assert again["existing"] == 1
    seen = view(client, "orders")
    assert seen["lost_actions"] == []
    assert [r["id"] for r in by_id(seen)["GET /orders/{orderId}"]["requests"]] == [request_id]


def test_a_path_written_as_the_action_is_not_a_lost_action():
    """``/health`` as an action is the adapter's documented fallback (the name
    is the path). Only a plain name the connection does not hold is lost."""
    contract = {"operations": []}
    doc = {"adapter": "http", "actions": {"ping": {"method": "GET", "path": "/ping"}}}
    steps = [("s1", "Health", "/health", False, True), ("s2", "Ping", "ping", False, True),
             ("s3", "Gone", "getOrder", False, True), ("s4", "Flow", "getOrder", True, False)]
    lost = compare(contract, doc, steps).lost
    assert [(g.name, g.sends, g.steps, g.requests) for g in lost] == [
        ("getOrder", "GET /", 2, {"s3": "Gone"})]


# -- Decision 38: coverage ---------------------------------------------------------


def test_a_step_of_a_longer_scenario_covers_an_operation(client):
    conn(client, "orders", **HTTP, default=True, actions={
        "create": {"method": "POST", "path": "/orders"},
        "read": {"method": "GET", "path": "/orders/${request.id}"},
        "legacy": {"method": "GET", "path": "/v0/orders"},
    })
    upload(client, "orders")
    steps = [
        {"id": "s1", "kind": "action", "target": "http", "action": "create",
         "payload": {"amount": 1}, "config": {"connection": "orders"}},
        {"id": "s2", "kind": "action", "target": "http", "action": "read"},  # the default
        {"id": "s3", "kind": "action", "target": "http", "action": "legacy",
         "config": {"connection": "orders"}},
        {"id": "s4", "kind": "http", "config": {"url": "http://orders.test/v1/login"}},
    ]
    made = client.post("/scenarios", json={"scenario": {"name": "order flow", "steps": steps}})
    assert made.status_code == 201, made.text
    contract = view(client, "orders")
    found = by_id(contract)
    assert found["POST /orders"]["state"] == "scenario"
    assert found["POST /orders"]["scenarios"] == [{"id": made.json()["id"], "name": "order flow"}]
    assert found["GET /orders/{orderId}"]["state"] == "scenario"  # reached as the type default
    assert found["POST /login"]["state"] == "none"  # an http node reaches no connection
    assert contract["covered"] == 2 and contract["with_request"] == 0
    assert contract["unmatched_actions"] == [
        {"name": "legacy", "label": "GET /v0/orders", "steps": 1}]


def test_the_view_resolves_a_step_as_the_adapter_does():
    contract = parse_openapi({"openapi": "3.0.0", "paths": {
        "/health": {"get": {}}, "/": {"post": {}},
    }})
    doc = {"adapter": "http", "actions": {}}
    steps = [("a", "bare path", "/health", False, True),
             ("b", "unknown name with a payload", "anything", True, False)]
    states = {s.operation["id"]: s.state for s in compare(contract, doc, steps).operations}
    assert states == {"POST /": "scenario", "GET /health": "request"}
    # a connection that is not http holds no action of its own
    assert compare(contract, {"adapter": "tcp", "actions": {"x": {}}}, []).unmatched == []


# -- Decision 39: where it shows ---------------------------------------------------


def test_the_actions_route_carries_the_operation_of_an_own_action(client):
    conn(client, "orders", **HTTP)
    upload(client, "orders")
    add(client, "orders", operations=["PUT /orders/{orderId}"])
    listed = client.get("/connections/orders/actions").json()["actions"]
    own = listed[0]
    assert own["name"] == "updateOrder" and own["source"] == "connection"
    assert own["label"] == "PUT /orders/${request.orderId}"
    assert own["operation"] == "PUT /orders/{orderId}"
    assert own["sample"]["orderId"] == "ord_1" and own["sample"]["amount"] == 1500
    assert {p["name"]: p["required"] for p in own["params"]} == {"orderId": True, "dry_run": False}
    catalog = next(a for a in listed if a["source"] == "catalog")
    assert catalog["operation"] == "" and catalog["sample"] is None


def test_a_service_counts_the_operations_of_its_connections(client):
    assert client.post("/services", json={"name": "orders-api"}).status_code == 201
    conn(client, "orders", **HTTP, service="orders-api")
    conn(client, "orders_admin", **HTTP, service="orders-api")
    detail = client.get("/services/orders-api").json()
    assert [i["contract"] for i in detail["interfaces"]] == [None, None]
    upload(client, "orders")
    add(client, "orders", operations=["GET /orders", "POST /orders"])
    detail = client.get("/services/orders-api").json()
    assert {i["connection"]: i["contract"] for i in detail["interfaces"]} == {
        "orders": {"title": "Orders API", "version": "1.4.0",
                   "operations": 8, "covered": 2, "with_request": 2},
        "orders_admin": None,
    }
    row = next(s for s in client.get("/services").json()["services"] if s["name"] == "orders-api")
    assert row["operations"] == 8 and row["operations_covered"] == 2 and row["requests"] == 2


# -- Decisions 32 and 40: lifetime -------------------------------------------------


def test_deleting_a_contract_leaves_the_actions_and_the_requests(client):
    conn(client, "orders", **HTTP)
    upload(client, "orders")
    created = add(client, "orders", operations=["GET /orders"]).json()["requests_created"][0]
    assert client.delete("/connections/orders/contract").status_code == 204
    assert client.delete("/connections/orders/contract").status_code == 404
    assert client.get("/connections/orders/contract").status_code == 404
    assert material(client, "orders")["actions"]["listOrders"]["path"] == "/orders"
    assert client.get(f"/scenarios/{created['id']}").status_code == 200
    own = client.get("/connections/orders/actions").json()["actions"][0]
    assert own["name"] == "listOrders" and own["operation"] == "" and own["sample"] is None


def test_a_contract_outlives_its_connection(client):
    conn(client, "orders", **HTTP)
    upload(client, "orders")
    assert client.delete("/connections/orders").status_code == 204
    listed = client.get("/contracts").json()["contracts"]
    assert [(c["connection"], c["orphan"]) for c in listed] == [("orders", True)]
    assert view(client, "orders")["orphan"] is True
    assert upload(client, "orders").status_code == 404  # no connection to hang a new one on
    conn(client, "orders", **HTTP)  # the delete is reverted, or the name is registered again
    assert view(client, "orders")["orphan"] is False
    assert client.delete("/connections/orders").status_code == 204
    assert client.delete("/connections/orders/contract").status_code == 204  # an orphan can go
    assert client.get("/contracts").json() == {"contracts": []}
