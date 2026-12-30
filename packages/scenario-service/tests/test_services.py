"""The service registry (ADR-0022, phase 1).

A service record says who a system is. A connection names its service. Which
scenarios cover a service is derived from the steps, by the rule the run
applies. These tests hold each numbered decision of the ADR.
"""
from __future__ import annotations

import json
import os

os.environ["DATABASE_URL"] = ":memory:"

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from api.agent_tools import StoresBackend, ToolError
from api.connection_store import ConnectionDraft, ConnectionStore, UnknownService
from api.main import app
from api.service_index import build_coverage
from api.service_store import (
    FORMAT,
    ServiceDraft,
    ServiceExists,
    ServiceInUse,
    ServiceStore,
    UnknownDependency,
)
from api.store import SQLiteScenarioStore
from models.scenario import ScenarioDraft


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def svc(client, name: str, **fields) -> dict:
    r = client.post("/services", json={"name": name, **fields})
    assert r.status_code == 201, r.text
    return r.json()


def conn(client, name: str, **doc) -> dict:
    r = client.put(f"/connections/{name}", json=doc)
    assert r.status_code == 200, r.text
    return r.json()


def scenario(client, name: str, steps: list[dict]) -> str:
    r = client.post("/scenarios", json={"scenario": {"name": name, "steps": steps}})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def action(step_id: str, target: str = "tcp_iso8583", connection: str | None = None) -> dict:
    step = {"id": step_id, "kind": "action", "target": target, "action": "send"}
    if connection:
        step["config"] = {"connection": connection}
    return step


def covering(client, service: str) -> dict[str, dict]:
    detail = client.get(f"/services/{service}").json()
    return {s["id"]: s for s in detail["scenarios"]}


# -- Decision 5: empty on a fresh installation ---------------------------------------


def test_a_fresh_installation_has_no_service(client):
    body = client.get("/services").json()
    assert body["services"] == [] and body["total"] == 0
    # the bundled example connections exist and none of them names a service
    assert body["unassigned_connections"] == len(client.get("/connections").json())


# -- Decisions 1 to 3: the record and its bounds ---------------------------------------


@pytest.mark.parametrize("name", ["A", "a", "Switch", "sw_1", "-sw", "sw one", "s" * 64, ""])
def test_a_name_outside_the_pattern_is_refused(client, name):
    assert client.post("/services", json={"name": name}).status_code == 422


@pytest.mark.parametrize(
    "field,value",
    [
        ("title", "t" * 121),
        ("description", "d" * 4001),
        ("owner", "o" * 121),
        ("contact", "c" * 201),
        ("tier", "gold"),
        ("lifecycle", "live"),
        ("tags", [f"t{i}" for i in range(21)]),
        ("tags", ["x" * 41]),
        ("links", [{"label": "l", "url": "https://x.test"}] * 21),
        ("links", [{"label": "", "url": "https://x.test"}]),
        ("depends_on", [f"svc-{i}" for i in range(51)]),
        ("depends_on", ["Not A Name"]),
        ("host", "10.0.0.1"),  # a service holds no address: unknown keys are refused
        ("password", "x"),
    ],
)
def test_a_field_outside_its_bound_is_refused(client, field, value):
    r = client.post("/services", json={"name": "bounds", field: value})
    assert r.status_code == 422, r.text
    assert client.get("/services/bounds").status_code == 404


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@repo.test/switch",
        "https://token@repo.test/switch",
        "javascript:alert(1)",
        "ftp://repo.test/switch",
        "repo.test/switch",
        "https:///nohost",
    ],
)
def test_a_link_with_user_information_or_another_scheme_is_refused(client, url):
    r = client.post("/services", json={"name": "linked", "links": [{"label": "repo", "url": url}]})
    assert r.status_code == 422, r.text


def test_a_plain_link_is_kept(client):
    link = {"label": "runbook", "url": "https://wiki.test/runbooks/switch?tab=1"}
    assert svc(client, "linked", links=[link])["links"] == [link]


def test_create_read_update(client):
    made = svc(client, "switch", title="Card switch", owner="acquiring", tier="critical",
               lifecycle="planned", tags=["iso8583", "iso8583", " core "])
    assert made["tags"] == ["iso8583", "core"] and made["created_at"]
    assert client.post("/services", json={"name": "switch"}).status_code == 409
    r = client.put("/services/switch", json={"title": "Switch", "owner": "acquiring"})
    assert r.status_code == 200
    saved = client.get("/services/switch").json()
    assert saved["title"] == "Switch" and saved["tier"] == "standard"  # a PUT is the whole record
    assert saved["created_at"] == made["created_at"]
    assert client.put("/services/absent", json={}).status_code == 404
    assert client.get("/services/absent").status_code == 404


def test_the_list_filters_combine(client):
    svc(client, "switch", owner="acquiring", tier="critical", tags=["core"])
    svc(client, "fraud-api", owner="risk", tier="standard", tags=["core", "http"],
        description="scores every authorisation")
    svc(client, "old-host", owner="acquiring", lifecycle="retired")
    names = lambda q: [s["name"] for s in client.get(f"/services{q}").json()["services"]]
    assert names("") == ["fraud-api", "old-host", "switch"]
    assert names("?owner=acquiring") == ["old-host", "switch"]
    assert names("?owner=acquiring&tier=critical") == ["switch"]
    assert names("?lifecycle=retired") == ["old-host"]
    assert names("?tag=core") == ["fraud-api", "switch"]
    assert names("?q=scores+authorisation") == ["fraud-api"]
    assert names("?q=risk") == ["fraud-api"]
    assert client.get("/services?tier=gold").status_code == 400
    assert client.get("/services?lifecycle=live").status_code == 400
    body = client.get("/services?owner=risk").json()
    assert body["total"] == 3 and body["owners"] == ["acquiring", "risk"]
    assert body["tags"] == ["core", "http"]


# -- Decision 2: depends_on ------------------------------------------------------------


def test_depends_on_names_registered_services_only(client):
    svc(client, "hsm")
    r = client.post("/services", json={"name": "switch", "depends_on": ["hsm", "ghost"]})
    assert r.status_code == 400 and "ghost" in r.json()["detail"]
    svc(client, "switch", depends_on=["hsm"])
    r = client.put("/services/switch", json={"depends_on": ["switch"]})
    assert r.status_code == 400 and "itself" in r.json()["detail"]
    # a cycle is legal: two systems that call each other exist
    assert client.put("/services/hsm", json={"depends_on": ["switch"]}).status_code == 200
    detail = client.get("/services/hsm").json()
    assert [d["name"] for d in detail["depends_on_services"]] == ["switch"]
    assert [d["name"] for d in detail["used_by"]] == ["switch"]


# -- Decisions 6 and 7: membership is one field on the connection ------------------------


def test_a_connection_names_one_registered_service(client):
    svc(client, "switch")
    saved = conn(client, "sw_auth", adapter="tcp", host="sw.test", port=5000, service="switch")
    assert saved["service"] == "switch"
    r = client.put("/connections/sw_other", json={"adapter": "tcp", "service": "ghost"})
    assert r.status_code == 400 and "ghost" in r.json()["detail"]
    assert client.get("/connections/sw_other").status_code == 404
    r = client.put("/connections/sw_other", json={"adapter": "tcp", "service": "Not A Name"})
    assert r.status_code == 422


def test_an_empty_service_clears_the_membership(client):
    svc(client, "switch")
    conn(client, "sw_auth", adapter="tcp", host="sw.test", port=5000, service="switch")
    assert conn(client, "sw_auth", adapter="tcp", host="sw.test", port=5000, service="")["service"] == ""
    assert client.get("/services/switch").json()["interfaces"] == []


def test_the_connection_list_filters_by_service(client):
    svc(client, "switch")
    conn(client, "sw_auth", adapter="tcp", host="sw.test", port=5000, service="switch")
    conn(client, "loose", adapter="tcp", host="x.test", port=1)
    assert [c["name"] for c in client.get("/connections?service=switch").json()] == ["sw_auth"]
    unassigned = [c["name"] for c in client.get("/connections?service=none").json()]
    assert "loose" in unassigned and "sw_auth" not in unassigned
    assert client.get("/services").json()["unassigned_connections"] == len(unassigned)


def test_direction_gives_the_role(client):
    svc(client, "issuer")
    conn(client, "issuer_out", adapter="tcp", host="issuer.test", port=7000, service="issuer")
    conn(client, "issuer_listen", adapter="tcp", port=7100, mode="inbound", service="issuer")
    roles = {i["connection"]: i["role"] for i in client.get("/services/issuer").json()["interfaces"]}
    assert roles == {"issuer_out": "interface", "issuer_listen": "stand_in"}
    row = client.get("/services").json()["services"][0]
    assert (row["interfaces"], row["stand_ins"]) == (1, 1)


def test_the_assistant_tool_path_refuses_an_unknown_service_too(client):
    svc(client, "switch")
    backend = StoresBackend(app.state)
    assert backend.put_connection("via_tool", {"adapter": "tcp", "service": "switch"})["service"] == "switch"
    with pytest.raises(ToolError, match="ghost"):
        backend.put_connection("via_tool_2", {"adapter": "tcp", "service": "ghost"})


def test_a_store_used_alone_checks_the_name_only_when_wired():
    store = ConnectionStore(":memory:")
    store.upsert("a", ConnectionDraft(adapter="tcp", service="anything"))  # not wired: no check
    store.service_exists = lambda name: name == "switch"
    with pytest.raises(UnknownService):
        store.upsert("b", ConnectionDraft(adapter="tcp", service="ghost"))
    assert store.upsert("b", ConnectionDraft(adapter="tcp", service="switch")).service == "switch"
    assert [c.name for c in store.in_service("switch")] == ["b"]


# -- the change journal still restores (CLAUDE.md invariant 2) ---------------------------


def _tool_ctx(client):
    """A tool context over the app's stores, as the in-process assistant
    builds it: sync handlers, with a bridge to the app's event loop."""
    from api.agent_tools import ChangeJournal, ToolContext

    async def _run(coro):
        return await coro

    return ToolContext(stores=app.state, journal=ChangeJournal(),
                       run_async=lambda coro: client.portal.call(_run, coro))


def test_a_revert_brings_back_the_membership_while_the_service_exists(client):
    from api.agent_tools import dispatch

    svc(client, "switch")
    conn(client, "acq", service="switch", port=7000)
    ctx = _tool_ctx(client)
    assert dispatch(ctx, "upsert_connection", {"name": "acq", "config": {"adapter": "tcp", "port": 7001}})["ok"]
    assert client.get("/connections/acq").json()["service"] == ""  # the write replaced it

    assert ctx.journal.revert(ctx) == 1
    back = client.get("/connections/acq").json()
    assert (back["port"], back["service"]) == (7000, "switch")


def test_a_revert_still_restores_a_connection_whose_service_was_deleted_since(client):
    from api.agent_tools import dispatch

    svc(client, "switch")
    conn(client, "acq", service="switch", port=7000)
    conn(client, "gone", service="switch", port=7100)
    ctx = _tool_ctx(client)
    # a journalled update and a journalled delete, both with `before` naming the service
    assert dispatch(ctx, "upsert_connection", {"name": "acq", "config": {"adapter": "tcp", "port": 7001}})["ok"]
    assert dispatch(ctx, "delete_connection", {"name": "gone"})["ok"]
    assert client.delete("/services/switch").status_code == 204  # nothing names it now

    assert ctx.journal.revert(ctx) == 2  # neither record is skipped
    acq, gone = client.get("/connections/acq").json(), client.get("/connections/gone").json()
    assert (acq["port"], gone["port"]) == (7000, 7100)
    assert (acq["service"], gone["service"]) == ("", "")  # back, without the membership


class _RefusingBackend:
    """A backend whose connection save fails the way the REST backend reports it."""

    def __init__(self, message: str) -> None:
        self.message, self.calls = message, []

    def put_connection(self, name: str, config: dict) -> dict:
        self.calls.append(dict(config))
        if config.get("service"):
            raise RuntimeError(self.message)
        return config


def test_the_restore_reads_the_refusal_through_the_rest_backend_wording(client):
    from payprobe_common.agent_toolkit import restore_one
    from payprobe_common.connection_resolution import UNKNOWN_SERVICE_PHRASE

    # the words the route really answers with
    refused = client.put("/connections/x", json={"adapter": "tcp", "service": "ghost"})
    assert refused.status_code == 400 and UNKNOWN_SERVICE_PHRASE in refused.json()["detail"]

    backend = _RefusingBackend(f"HTTP 400 http://scenario-service:8000/connections/acq: {refused.json()['detail']}")
    record = {"resource": "connection", "key": "acq", "before": {"name": "acq", "port": 7000, "service": "ghost"}}
    restore_one(SimpleNamespace(backend=backend), record)
    assert backend.calls == [{"port": 7000, "service": "ghost"}, {"port": 7000}]


def test_the_restore_does_not_drop_the_membership_for_any_other_failure():
    from payprobe_common.agent_toolkit import restore_one

    backend = _RefusingBackend("HTTP 0 http://scenario-service:8000/connections/acq: connection error")
    record = {"resource": "connection", "key": "acq", "before": {"name": "acq", "port": 7000, "service": "switch"}}
    with pytest.raises(RuntimeError, match="connection error"):
        restore_one(SimpleNamespace(backend=backend), record)
    assert len(backend.calls) == 1  # no second save without the service


# -- Decision 8: delete rules ------------------------------------------------------------


def test_a_service_in_use_is_not_deleted_and_nothing_cascades(client):
    svc(client, "hsm")
    svc(client, "switch", depends_on=["hsm"])
    conn(client, "hsm_cmd", adapter="payshield", host="hsm.test", port=1500, service="hsm")
    r = client.delete("/services/hsm")
    assert r.status_code == 409
    assert r.json()["detail"]["connections"] == ["hsm_cmd"]
    assert r.json()["detail"]["services"] == ["switch"]
    assert client.get("/connections/hsm_cmd").json()["service"] == "hsm"
    # deleting the connection needs nothing from the registry
    assert client.delete("/connections/hsm_cmd").status_code == 204
    assert client.delete("/services/hsm").json()["detail"]["connections"] == []
    assert client.put("/services/switch", json={"depends_on": []}).status_code == 200
    assert client.delete("/services/hsm").status_code == 204
    assert client.delete("/services/hsm").status_code == 404


# -- Decision 9: derived views -------------------------------------------------------------


def test_a_picked_connection_covers_its_service(client):
    svc(client, "switch")
    conn(client, "sw_auth", adapter="tcp", host="sw.test", port=5000, service="switch")
    conn(client, "elsewhere", adapter="tcp", host="x.test", port=1)
    hit = scenario(client, "auth approves", [action("s1", connection="sw_auth")])
    miss = scenario(client, "other host", [action("s1", connection="elsewhere")])
    found = covering(client, "switch")
    assert hit in found and miss not in found
    assert found[hit]["via"] == "direct" and found[hit]["connections"] == ["sw_auth"]
    assert found[hit]["name"] == "auth approves" and found[hit]["test_class"] == "e2e"


def test_a_bare_step_covers_the_service_of_its_type_default(client):
    """The text search this index replaces missed exactly this case."""
    svc(client, "ledger")
    conn(client, "ledger_grpc", adapter="grpc", host="ledger.test", port=9090,
         service="ledger", default=True)
    bare = scenario(client, "post entry", [action("s1", target="grpc")])
    other_type = scenario(client, "bare iso", [action("s1", target="tcp_iso8583")])
    found = covering(client, "ledger")
    assert bare in found and other_type not in found
    # the default moves: the coverage follows it
    conn(client, "ledger_grpc", adapter="grpc", host="ledger.test", port=9090,
         service="ledger", default=False)
    assert bare not in covering(client, "ledger")


def test_a_group_step_covers_the_service_of_every_enabled_member(client):
    svc(client, "issuer-a")
    svc(client, "issuer-b")
    svc(client, "issuer-c")
    conn(client, "iss_a", adapter="tcp", host="a.test", port=1, service="issuer-a")
    conn(client, "iss_b", adapter="tcp", host="b.test", port=2, service="issuer-b")
    conn(client, "iss_c", adapter="tcp", host="c.test", port=3, service="issuer-c", disabled=True)
    r = client.post("/participant-groups", json={
        "name": "issuers",
        "members": [{"connection": "iss_a"}, {"connection": "iss_b"}, {"connection": "iss_c"}],
    })
    assert r.status_code == 201, r.text
    sid = scenario(client, "fan out", [action("s1", connection="issuers")])
    assert sid in covering(client, "issuer-a") and sid in covering(client, "issuer-b")
    assert sid not in covering(client, "issuer-c")  # out of rotation, as in a run
    by_id = scenario(client, "fan out by id", [action("s1", connection=r.json()["id"])])
    assert by_id in covering(client, "issuer-a")


def test_a_call_node_covers_what_its_sub_scenario_covers(client):
    svc(client, "hsm")
    svc(client, "switch")
    conn(client, "hsm_cmd", adapter="payshield", host="hsm.test", port=1500, service="hsm")
    conn(client, "sw_auth", adapter="tcp", host="sw.test", port=5000, service="switch")
    leaf = scenario(client, "translate pin", [action("s1", target="payshield", connection="hsm_cmd")])
    middle = scenario(client, "pin flow", [
        {"id": "c1", "kind": "call", "config": {"scenario_id": leaf}},
    ])
    top = scenario(client, "auth with pin", [
        action("s1", connection="sw_auth"),
        {"id": "c1", "kind": "call", "config": {"scenario_id": middle}},
    ])
    hsm = covering(client, "hsm")
    assert hsm[leaf]["via"] == "direct"
    assert hsm[middle]["via"] == "call" and hsm[top]["via"] == "call"
    assert hsm[top]["connections"] == ["hsm_cmd"]
    switch = covering(client, "switch")
    assert switch[top]["via"] == "direct" and leaf not in switch and middle not in switch


# -- phase 3: the collection (Decisions 25 and 28) -------------------------------------------


def test_a_scenario_of_one_action_step_is_a_request_of_the_service(client):
    svc(client, "rq-switch")
    conn(client, "rq_sw", adapter="tcp", host="sw.test", port=5000, service="rq-switch")
    one = dict(action("s1", connection="rq_sw"), action="send_0100", assertions=[
        {"field": "response.response_code", "operator": "eq", "expected": "00"},
        {"field": "response.mti", "operator": "eq", "expected": "0110"},
    ])
    request = scenario(client, "RQ authorise", [one])
    longer = scenario(client, "RQ auth then reverse", [
        action("s1", connection="rq_sw"), action("s2", connection="rq_sw")])
    leaf = scenario(client, "RQ echo", [action("s1", connection="rq_sw")])
    caller = scenario(client, "RQ calls echo", [
        {"id": "c1", "kind": "call", "config": {"scenario_id": leaf}}])
    found = covering(client, "rq-switch")
    assert found[request]["request"] is True
    assert (found[request]["target"], found[request]["action"]) == ("tcp_iso8583", "send_0100")
    assert found[request]["checks"] == 2 and found[request]["connections"] == ["rq_sw"]
    # two steps, and one step that is not an action: scenarios, not requests
    assert found[longer]["request"] is False and found[longer]["action"] is None
    assert found[caller]["request"] is False and found[caller]["via"] == "call"
    assert found[leaf]["request"] is True and found[leaf]["checks"] == 0
    row = next(s for s in client.get("/services").json()["services"] if s["name"] == "rq-switch")
    assert (row["scenarios"], row["requests"]) == (4, 2)
    # a second step makes it a scenario again: derived on every read, never stored
    doc = client.get(f"/scenarios/{leaf}").json()
    doc["steps"].append(action("s2", connection="rq_sw"))
    saved = client.put(f"/scenarios/{leaf}", json={"scenario": doc})
    assert saved.status_code == 200, saved.text
    assert covering(client, "rq-switch")[leaf]["request"] is False


def actions_of(client, name: str) -> dict:
    r = client.get(f"/connections/{name}/actions")
    assert r.status_code == 200, r.text
    return r.json()


def test_the_actions_of_a_connection_come_from_the_catalog_of_its_type(client):
    conn(client, "ac_iso", adapter="tcp", protocol="iso8583", host="sw.test", port=5000)
    conn(client, "ac_hsm", adapter="tcp", protocol="header_echo", host="hsm.test", port=1500)
    conn(client, "ac_payshield", adapter="payshield", host="hsm.test", port=1500)
    conn(client, "ac_nats", adapter="nats", subject="auth.requests")
    conn(client, "ac_grpc", adapter="grpc", host="ledger.test", port=9090)
    iso = actions_of(client, "ac_iso")
    assert iso["type"] == "tcp/iso8583" and iso["mode"] == "outbound"
    assert {a["target"] for a in iso["actions"]} == {"tcp_iso8583"}
    assert {"send_message", "send_0100", "send_0800"} <= {a["name"] for a in iso["actions"]}
    assert all(a["source"] == "catalog" and a["group"] for a in iso["actions"])
    # the code and crypto nodes of the catalog run with no adapter: never offered,
    # and neither is the insight target, which is an adapter of its own
    offered = {a["name"] for a in iso["actions"]}
    assert not offered & {"tlv_parse", "generate_arqc", "iso8583_pack", "categorize"}
    # a payShield connection is not the default of a bare hsm step, and an hsm
    # step may still pick it: the family is wider than the type key
    for name in ("ac_hsm", "ac_payshield"):
        hsm = actions_of(client, name)
        assert {a["target"] for a in hsm["actions"]} == {"hsm"}, name
        assert "send_command" in {a["name"] for a in hsm["actions"]}
    assert {a["name"] for a in actions_of(client, "ac_nats")["actions"]} == {
        "request", "publish", "js_publish"}
    # no catalog target fits grpc: the list is empty and the editor says why
    assert actions_of(client, "ac_grpc")["actions"] == []
    assert client.get("/connections/ac_ghost/actions").status_code == 404


def test_a_connection_lists_its_own_named_actions_first_and_no_value(client):
    conn(client, "ac_http", adapter="http", base_url="https://probe:hunter2@pay.test/v1",
         headers={"X-Tenant": "acme"},
         actions={
             "authorize": {"method": "post", "path": "/payments?key=k-live-0001",
                           "headers": {"X-Trace": "t-1"}},
             "echo_test": {"method": "GET", "path": "/health"},
         })
    conn(client, "ac_db", adapter="db_probe_core", engine="sqlite", database=":memory:",
         queries={"by_rrn": {"sql": "select * from tx where rrn = ?", "params": ["rrn"]}})
    http = actions_of(client, "ac_http")
    names = [a["name"] for a in http["actions"]]
    assert names[:2] == ["authorize", "echo_test"]
    own = {a["name"]: a for a in http["actions"] if a["source"] == "connection"}
    assert own["authorize"]["label"] == "POST /payments" and own["authorize"]["target"] == "http"
    # the connection's own echo_test wins over the catalog action of that name
    assert names.count("echo_test") == 1 and own["echo_test"]["label"] == "GET /health"
    assert "send_refund" in names  # the catalog's http actions follow
    text = client.get("/connections/ac_http/actions").text
    for value in ("k-live-0001", "hunter2", "pay.test", "acme", "t-1"):
        assert value not in text
    db = actions_of(client, "ac_db")
    by_rrn = next(a for a in db["actions"] if a["name"] == "by_rrn")
    assert by_rrn["source"] == "connection"
    assert [p["name"] for p in by_rrn["params"]] == ["rrn"] and by_rrn["params"][0]["required"]
    assert "select" not in client.get("/connections/ac_db/actions").text
    assert "query" in {a["name"] for a in db["actions"]}


def test_the_family_of_a_type_is_the_inverse_of_the_target_rule():
    from payprobe_common import connection_resolution as resolution

    targets = ["http", "insight", "hsm", "db_probe_core", "tcp_iso8583", "nats", "kafka",
               "emv_tools", "switch", "mcp", "grpc"]
    fit = lambda adapter, protocol=None: resolution.targets_for_type(  # noqa: E731
        resolution.conn_type_key(adapter, protocol), targets)
    # emv_tools has no family of its own: its steps are code nodes, and the
    # route drops it because none of its actions runs on an adapter
    assert fit("tcp", "iso8583") == ["tcp_iso8583", "emv_tools", "switch"]
    assert fit("tcp", "header_echo") == fit("payshield") == fit("hsm_client") == ["hsm"]
    assert fit("db_probe_switch") == ["db_probe_core"]
    assert fit("insight") == ["insight"] and fit("mcp") == ["mcp"] and fit("grpc") == ["grpc"]
    # every target whose default a type holds is a target that type serves
    for target in targets:
        key = resolution.target_type_key(target)
        assert target in resolution.targets_for_type(key, targets)


# -- phase 2: which scenarios reach a connection (defect 2) ------------------------------


def usage(client, name: str) -> dict[str, list[str]]:
    r = client.get(f"/connections/{name}/usage")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["connection"] == name and body["total"] == len(body["scenarios"])
    return {u["name"]: u["how"] for u in body["scenarios"]}


def test_the_usage_of_a_connection_follows_the_rule_of_a_run(client):
    conn(client, "u_default", adapter="grpc", host="ledger.test", port=9090, default=True)
    conn(client, "u_member", adapter="tcp", host="a.test", port=1)
    conn(client, "u_idle", adapter="tcp", host="b.test", port=2)
    group = client.post("/participant-groups", json={
        "name": "u-group", "members": [{"connection": "u_member"}]})
    assert group.status_code == 201, group.text
    scenario(client, "U bare", [action("s1", target="grpc")])
    scenario(client, "U both", [action("s1", target="grpc"),
                                action("s2", target="grpc", connection="u_default")])
    scenario(client, "U group", [action("s1", connection="u-group")])
    leaf = scenario(client, "U leaf", [action("s1", connection="u_member")])
    scenario(client, "U parent", [{"id": "c1", "kind": "call", "config": {"scenario_id": leaf}}])

    # no service names any of these connections: the view does not need one
    assert usage(client, "u_default") == {"U bare": ["default"], "U both": ["default", "pick"]}
    # a group it is a member of, and a direct pick. The parent that only calls
    # the leaf is not listed: the leaf is, and it is the one to repoint.
    assert usage(client, "u_member") == {"U group": ["group"], "U leaf": ["pick"]}
    assert usage(client, "u_idle") == {}
    assert client.get("/connections/u_ghost/usage").status_code == 404


def test_the_delete_route_asks_no_usage_by_decision(client):
    """ADR-0022 item 24. The route deletes a connection that scenarios use:
    the assistant's journal revert deletes through it (invariant 2), and a
    person who confirmed the list in the portal deletes through it. The
    question is asked before the route: by the assistant tool, by the MCP
    tool ``delete_connection`` and by the Connections page. A guard added
    here must keep those three callers working, so this test fails first."""
    conn(client, "d_used", adapter="tcp", host="a.test", port=1)
    scenario(client, "D picks it", [action("s1", connection="d_used")])
    assert usage(client, "d_used") == {"D picks it": ["pick"]}
    assert client.delete("/connections/d_used").status_code == 204
    assert client.get("/connections/d_used").status_code == 404
    # the usage of a connection that is gone is a 404, not an empty list:
    # a caller that asks first cannot read "unused" for a name it mistyped
    assert client.get("/connections/d_used/usage").status_code == 404


def test_the_tool_layer_reads_the_registry_the_way_the_routes_answer(client, monkeypatch):
    """ADR-0022 Decision 22: `list_services` and `get_service`. The in-process
    backend calls the functions the routes call, so a model and the portal
    read one answer."""
    from api import agent_tools
    from api.agent_tools import dispatch

    board = {"rows": None, "asked": []}

    def orchestrator(path):
        board["asked"].append(path)
        if board["rows"] is None:
            raise ToolError("orchestrator unreachable at http://orchestrator:8100")
        return board["rows"]

    monkeypatch.setattr(agent_tools, "_run_api_get", orchestrator)

    svc(client, "t-switch", title="Card switch", owner="payments", tier="critical")
    svc(client, "t-other", tier="low")
    conn(client, "t_sw", adapter="tcp", host="sw.test", port=5000, service="t-switch")
    scenario(client, "T auth", [action("s1", connection="t_sw")])
    ctx = _tool_ctx(client)

    listed = dispatch(ctx, "list_services", {"tier": "critical"})
    assert listed["ok"], listed
    assert listed["result"] == client.get("/services", params={"tier": "critical"}).json()
    assert [s["name"] for s in listed["result"]["services"]] == ["t-switch"]
    bad = dispatch(ctx, "list_services", {"tier": "urgent"})
    assert bad["ok"] is False and "tier must be one of" in bad["error"]

    got = dispatch(ctx, "get_service", {"name": "t-switch"})
    assert got["ok"], got
    record = dict(got["result"])
    # the status board is the orchestrator's: not reachable in this test, and
    # the tool says so instead of failing the read
    assert record.pop("status") is None and "could not be read" in record.pop("status_note")
    assert record == client.get("/services/t-switch").json()
    assert [s["name"] for s in record["scenarios"]] == ["T auth"]
    # phase 3: the one-step scenario is a request, and the tool says so
    assert record["scenarios"][0]["request"] is True
    assert record["scenarios"][0]["action"] == "send"
    assert listed["result"]["services"][0]["requests"] == 1
    board["rows"] = [{"service": "t-switch", "environment": "uat", "run_id": "r1",
                      "verdict": "passed", "finished_at": "2026-12-27T10:00:00+00:00"}]
    with_board = dispatch(ctx, "get_service", {"name": "t-switch"})["result"]
    assert with_board["status"] == board["rows"] and "status_note" not in with_board
    assert board["asked"][-1] == "/services/status?service=t-switch"
    missing = dispatch(ctx, "get_service", {"name": "t-ghost"})
    assert missing["ok"] is False and "no service 't-ghost'" in missing["error"]
    assert ctx.journal.records == []  # reads journal nothing


def test_no_tool_writes_a_service():
    """T5: a model reads the registry, a person writes it. A model that may
    write a connection sets its `service` through the journalled connection
    tool, and the store refuses an unknown name."""
    from payprobe_common import agent_toolkit as tk

    about_services = {name: spec.tier for name, spec in tk.REGISTRY.items() if "service" in name}
    assert about_services == {"list_services": "read", "get_service": "read"}


def test_scenarios_that_call_each_other_do_not_hang_the_index():
    connections = {"c": {"adapter": "tcp", "service": "svc"}}
    rows = [
        {"id": "a", "project_id": "p", "document": {"name": "a", "steps": [
            {"id": "x", "kind": "call", "config": {"scenario_id": "b"}}]}},
        {"id": "b", "project_id": "p", "document": {"name": "b", "steps": [
            {"id": "x", "kind": "call", "config": {"scenario_id": "a"}},
            {"id": "y", "kind": "action", "target": "tcp", "config": {"connection": "c"}}]}},
        {"id": "d", "project_id": "p", "document": {"name": "d", "steps": [
            {"id": "x", "kind": "call", "config": {"scenario_id": "gone"}}]}},
    ]
    coverage = build_coverage(rows, connections, {})
    assert {e["id"]: e["via"] for e in coverage.for_service("svc")} == {"a": "call", "b": "direct"}
    assert coverage.scenarios == 3


def test_an_http_node_with_a_typed_url_covers_no_service(client):
    """Known gap, written in the ADR: the node dials its own URL and uses no
    connection, so the registry cannot know where it lands."""
    svc(client, "fraud-api")
    conn(client, "fraud_http", adapter="http", base_url="http://fraud.test", service="fraud-api",
         default=True)
    typed = scenario(client, "typed url", [
        {"id": "h1", "kind": "http", "config": {"method": "GET", "url": "http://fraud.test/score"}},
    ])
    assert typed not in covering(client, "fraud-api")


def test_the_interface_view_shows_the_address_per_environment_and_no_secret(client):
    svc(client, "fraud-api")
    conn(client, "fraud_http", adapter="http", service="fraud-api",
         base_url="https://probe:hunter2@fraud.test:8443/v1",
         api_key="k-live-0001",
         environment_overrides={
             "uat": {"base_url": "https://fraud.uat.test/v1", "api_key": "k-uat-0002"},
             "sit": {"api_key": "k-sit-0003"},  # same address: not listed
         })
    conn(client, "fraud_events", adapter="kafka", bootstrap_servers="k1.test:9092,k2.test:9092",
         topic="fraud.scored", service="fraud-api")
    r = client.get("/services/fraud-api")
    by_name = {i["connection"]: i for i in r.json()["interfaces"]}
    http = by_name["fraud_http"]
    assert http["address"] == "https://fraud.test:8443/v1" and http["type"] == "http"
    assert http["environments"] == [
        {"environment": "uat", "address": "https://fraud.uat.test/v1", "channel": ""}]
    assert by_name["fraud_events"]["address"] == "k1.test:9092, k2.test:9092"
    assert by_name["fraud_events"]["channel"] == "fraud.scored"
    for secret in ("hunter2", "k-live-0001", "k-uat-0002", "k-sit-0003"):
        assert secret not in r.text
    assert "hunter2" not in client.get("/services").text


# -- Decision 10: the index is cached until something it reads changes --------------------


def test_the_index_is_rebuilt_only_when_a_scenario_a_connection_or_a_group_changes(client):
    index = app.state.service_index
    svc(client, "switch")
    conn(client, "sw_auth", adapter="tcp", host="sw.test", port=5000, service="switch")
    client.get("/services")
    builds = index.builds
    client.get("/services")
    client.get("/services/switch")
    svc(client, "another")  # a service write does not change which step reaches what
    client.get("/services")
    assert index.builds == builds

    sid = scenario(client, "auth", [action("s1", connection="sw_auth")])
    assert sid in covering(client, "switch") and index.builds == builds + 1

    doc = client.get(f"/scenarios/{sid}").json()
    doc["steps"][0]["config"] = {}
    doc["steps"][0]["target"] = "grpc"
    body = {k: doc[k] for k in ("name", "steps")}
    assert client.put(f"/scenarios/{sid}", json={"scenario": body}).status_code == 200
    assert sid not in covering(client, "switch") and index.builds == builds + 2

    conn(client, "sw_auth", adapter="tcp", host="sw.test", port=5001, service="switch")
    client.get("/services")
    assert index.builds == builds + 3

    client.post("/participant-groups", json={"name": "g", "members": [{"connection": "sw_auth"}]})
    client.get("/services")
    assert index.builds == builds + 4

    assert client.delete(f"/scenarios/{sid}").status_code == 204
    client.get("/services")
    assert index.builds == builds + 5


@pytest.mark.asyncio
async def test_the_scenario_revision_token_moves_on_every_write():
    store = SQLiteScenarioStore(":memory:")
    draft = ScenarioDraft(name="one", steps=[])
    seen = [await store.revision_token()]

    async def moved() -> None:
        token = await store.revision_token()
        assert token not in seen, token
        seen.append(token)

    made = await store.create(draft)
    await moved()
    await store.update(made.id, ScenarioDraft(name="one b", steps=[]))
    await moved()
    await store.restore(made.id, 1)
    await moved()
    other = await store.create(ScenarioDraft(name="two", steps=[]))
    await moved()
    await store.delete(other.id)
    await moved()
    assert await store.revision_token() == seen[-1]  # a read moves nothing
    docs = await store.documents()
    assert [(d["id"], d["document"]["name"]) for d in docs] == [(made.id, "one")]
    assert docs[0]["project_id"]
    await store.close()


# -- Decision 1: the file ---------------------------------------------------------------


def test_the_file_carries_a_format_marker_and_survives_a_restart(tmp_path):
    path = tmp_path / "services.json"
    store = ServiceStore(str(path))
    store.create("hsm", ServiceDraft(owner="security"))
    store.create("switch", ServiceDraft(title="Switch", depends_on=["hsm"]))
    on_disk = json.loads(path.read_text())
    assert on_disk["format"] == FORMAT == 1
    assert sorted(on_disk["services"]) == ["hsm", "switch"]
    assert not list(tmp_path.glob("*.tmp"))  # written by temporary file plus rename
    again = ServiceStore(str(path))
    assert again.get("switch").depends_on == ["hsm"] and again.dependents("hsm") == ["switch"]
    assert again.revision == 0


def test_a_file_from_a_newer_release_is_refused_and_left_alone(tmp_path):
    path = tmp_path / "services.json"
    newer = json.dumps({"format": FORMAT + 1, "services": {"x": {"shape": "unknown"}}})
    path.write_text(newer)
    with pytest.raises(RuntimeError, match="newer release"):
        ServiceStore(str(path))
    assert path.read_text() == newer


def test_a_file_that_is_not_json_is_refused_and_left_alone(tmp_path):
    path = tmp_path / "services.json"
    path.write_text('{"format": 1, "services": {')
    with pytest.raises(RuntimeError, match="cannot be read"):
        ServiceStore(str(path))
    assert path.read_text() == '{"format": 1, "services": {'


def test_a_record_with_a_key_from_a_newer_release_still_reads(tmp_path):
    path = tmp_path / "services.json"
    path.write_text(json.dumps({"format": 1, "services": {
        "switch": {"title": "Switch", "builds": {"uat": {"version": "4.2.0"}}}}}))
    assert ServiceStore(str(path)).get("switch").title == "Switch"


def test_store_rules_without_the_api():
    store = ServiceStore(":memory:")
    store.create("hsm", ServiceDraft())
    with pytest.raises(ServiceExists):
        store.create("hsm", ServiceDraft())
    with pytest.raises(UnknownDependency) as exc:
        store.create("switch", ServiceDraft(depends_on=["hsm", "ghost"]))
    assert exc.value.names == ["ghost"]
    with pytest.raises(ValueError):
        store.create("Bad Name", ServiceDraft())
    with pytest.raises(ValidationError):
        ServiceDraft(unknown_key=1)
    store.create("switch", ServiceDraft(depends_on=["hsm"]))
    with pytest.raises(ServiceInUse) as in_use:
        store.delete("hsm", ["hsm_cmd"])
    assert (in_use.value.connections, in_use.value.services) == (["hsm_cmd"], ["switch"])
    with pytest.raises(KeyError):
        store.delete("ghost")
    store.delete("switch")
    store.delete("hsm")
    assert store.list() == []
