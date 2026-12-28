"""Builds and impact of a service (ADR-0022 phase 5, Decisions 42, 43, 46).

A build is what a caller declares is deployed in an environment. The record
keeps it apart from the editable fields. Impact answers "this service
changed, what do I run".
"""
from __future__ import annotations

import json
import os

os.environ["DATABASE_URL"] = ":memory:"

import pytest
from fastapi.testclient import TestClient

from api.main import app
from api.service_routes import IMPACT_MAX_DEPTH
from api.service_store import MAX_BUILDS, BuildDraft, ServiceDraft, ServiceStore, TooManyBuilds


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def env(client) -> str:
    """A registered environment made for the test, removed afterwards."""
    name = "builds-uat"
    assert client.put(f"/environments/{name}", json={"name": "UAT", "adapters": {}}).status_code == 200
    yield name
    client.delete(f"/environments/{name}")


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


def action(step_id: str, connection: str) -> dict:
    return {"id": step_id, "kind": "action", "target": "tcp_iso8583", "action": "send",
            "config": {"connection": connection}}


# -- Decision 42 and 43: the declared build -------------------------------------------


def test_a_build_is_declared_per_environment_and_read_with_the_service(client, env):
    svc(client, "switch")
    r = client.put(f"/services/switch/builds/{env}",
                   json={"version": "4.2.0", "source": "pipeline 811"})
    assert r.status_code == 200, r.text
    made = r.json()
    assert made["version"] == "4.2.0" and made["source"] == "pipeline 811"
    assert made["set_by"] and made["set_at"]
    assert client.get("/services/switch").json()["builds"] == {env: made}
    listed = {s["name"]: s for s in client.get("/services").json()["services"]}
    assert listed["switch"]["builds"] == {env: made}


def test_a_fresh_service_has_no_build(client):
    assert svc(client, "switch")["builds"] == {}


def test_the_same_build_again_keeps_who_declared_it_first():
    store = ServiceStore(":memory:")
    store.create("switch", ServiceDraft())
    first = store.set_build("switch", "uat", BuildDraft(version="4.2.0", source="ci"), "anna")
    revision = store.revision
    again = store.set_build("switch", "uat", BuildDraft(version="4.2.0", source="ci"), "pipeline")
    assert again == first and again.set_by == "anna"
    assert store.revision == revision  # nothing was written
    changed = store.set_build("switch", "uat", BuildDraft(version="4.2.1", source="ci"), "pipeline")
    assert changed.set_by == "pipeline" and changed.version == "4.2.1"
    assert store.revision == revision + 1


def test_a_save_of_the_record_keeps_the_builds(client, env):
    svc(client, "switch", title="Switch")
    client.put(f"/services/switch/builds/{env}", json={"version": "4.2.0"})
    saved = client.put("/services/switch", json={"title": "Card switch", "owner": "acquiring"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["builds"][env]["version"] == "4.2.0"
    assert client.get("/services/switch").json()["builds"][env]["version"] == "4.2.0"


def test_the_record_save_does_not_take_builds(client, env):
    svc(client, "switch")
    r = client.put("/services/switch", json={"builds": {env: {"version": "9"}}})
    assert r.status_code == 422
    r = client.post("/services", json={"name": "hsm", "builds": {env: {"version": "9"}}})
    assert r.status_code == 422
    assert client.get("/services/hsm").status_code == 404


def test_a_build_needs_a_registered_environment_and_a_registered_service(client, env):
    svc(client, "switch")
    r = client.put("/services/switch/builds/no-such-env", json={"version": "1"})
    assert r.status_code == 400 and "no environment 'no-such-env'" in r.json()["detail"]
    r = client.put(f"/services/ghost/builds/{env}", json={"version": "1"})
    assert r.status_code == 404
    assert client.get("/services/switch").json()["builds"] == {}


@pytest.mark.parametrize("body", [
    {},
    {"version": ""},
    {"version": "   "},
    {"version": "x" * 201},
    {"version": "1", "source": "s" * 201},
    {"version": "1\n2"},
    {"version": "1", "source": "https://user:secret@ci.example/run/7"},
    {"version": "1", "set_by": "someone-else"},
])
def test_a_build_outside_its_bounds_is_refused(client, env, body):
    svc(client, "switch")
    assert client.put(f"/services/switch/builds/{env}", json=body).status_code == 422
    assert client.get("/services/switch").json()["builds"] == {}


def test_a_source_may_be_a_plain_url(client, env):
    svc(client, "switch")
    r = client.put(f"/services/switch/builds/{env}",
                   json={"version": " 4.2.0 ", "source": "https://ci.example/run/7"})
    assert r.status_code == 200
    assert r.json()["version"] == "4.2.0" and r.json()["source"] == "https://ci.example/run/7"


def test_a_build_is_deleted_also_after_its_environment_is_gone(client):
    name = "builds-gone"
    client.put(f"/environments/{name}", json={"name": "Gone", "adapters": {}})
    svc(client, "switch")
    assert client.put(f"/services/switch/builds/{name}", json={"version": "1"}).status_code == 200
    assert client.delete(f"/environments/{name}").status_code in (200, 204)
    # the key stays (a renamed environment leaves it), and it can be cleared
    assert name in client.get("/services/switch").json()["builds"]
    assert client.delete(f"/services/switch/builds/{name}").status_code == 204
    assert client.get("/services/switch").json()["builds"] == {}
    assert client.delete(f"/services/switch/builds/{name}").status_code == 404
    assert client.delete(f"/services/ghost/builds/{name}").status_code == 404


def test_a_service_holds_a_build_for_a_bounded_number_of_environments():
    store = ServiceStore(":memory:")
    store.create("switch", ServiceDraft())
    for i in range(MAX_BUILDS):
        store.set_build("switch", f"env-{i}", BuildDraft(version="1"), "t")
    with pytest.raises(TooManyBuilds):
        store.set_build("switch", "one-more", BuildDraft(version="1"), "t")
    # replacing a stored one is still allowed
    assert store.set_build("switch", "env-0", BuildDraft(version="2"), "t").version == "2"


def test_builds_survive_a_restart_and_a_file_without_them_still_reads(tmp_path):
    path = tmp_path / "services.json"
    store = ServiceStore(str(path))
    store.create("switch", ServiceDraft())
    store.create("hsm", ServiceDraft())
    store.set_build("switch", "uat", BuildDraft(version="4.2.0", source="ci"), "anna")
    on_disk = json.loads(path.read_text())
    assert on_disk["format"] == 1
    assert on_disk["services"]["switch"]["builds"]["uat"]["set_by"] == "anna"
    assert "builds" not in on_disk["services"]["hsm"]  # nothing is written for none
    again = ServiceStore(str(path))
    assert again.get("switch").builds["uat"].version == "4.2.0"
    assert again.get("hsm").builds == {}
    # a delete of the last build removes the key again
    again.delete_build("switch", "uat")
    assert "builds" not in json.loads(path.read_text())["services"]["switch"]


def test_a_build_write_does_not_rebuild_the_coverage_index(client, env):
    svc(client, "switch")
    conn(client, "sw", adapter="tcp", host="127.0.0.1", port=9100, service="switch")
    scenario(client, "auth", [action("s1", "sw")])
    index = app.state.service_index
    assert len(client.get("/services/switch").json()["scenarios"]) == 1
    before = index.builds
    client.put(f"/services/switch/builds/{env}", json={"version": "1"})
    client.delete(f"/services/switch/builds/{env}")
    client.get("/services/switch")
    assert index.builds == before


# -- Decision 46: impact ----------------------------------------------------------------


def _chain(client, n: int) -> list[str]:
    """s0 <- s1 <- ... : each service depends on the one before it."""
    names = [f"s{i}" for i in range(n)]
    for i, name in enumerate(names):
        svc(client, name, depends_on=[names[i - 1]] if i else [])
    return names


def test_impact_lists_the_service_its_dependents_and_their_scenarios(client):
    svc(client, "hsm", tier="critical")
    svc(client, "switch", depends_on=["hsm"])
    svc(client, "gateway", depends_on=["switch"])
    svc(client, "reports")  # depends on nothing: never in the set
    conn(client, "hsm_a", adapter="tcp", host="127.0.0.1", port=1500, service="hsm")
    conn(client, "sw", adapter="tcp", host="127.0.0.1", port=9100, service="switch")
    conn(client, "gw", adapter="tcp", host="127.0.0.1", port=9200, service="gateway")
    conn(client, "rep", adapter="tcp", host="127.0.0.1", port=9300, service="reports")
    pin = scenario(client, "pin check", [action("s1", "hsm_a")])
    both = scenario(client, "auth with pin", [action("s1", "hsm_a"), action("s2", "sw")])
    pay = scenario(client, "gateway pay", [action("s1", "gw")])
    scenario(client, "report", [action("s1", "rep")])

    r = client.get("/services/hsm/impact")
    assert r.status_code == 200, r.text
    doc = r.json()
    assert doc["service"] == "hsm" and doc["depth"] == IMPACT_MAX_DEPTH and not doc["truncated"]
    assert [(s["name"], s["depth"], s["through"], s["scenarios"]) for s in doc["services"]] == [
        ("hsm", 0, "", 2), ("switch", 1, "hsm", 1), ("gateway", 2, "switch", 1),
    ]
    assert doc["services"][0]["tier"] == "critical"
    by_id = {s["id"]: s for s in doc["scenarios"]}
    assert set(by_id) == {pin, both, pay}  # each once
    assert by_id[both]["services"] == ["hsm", "switch"]
    assert by_id[pin]["request"] is True and by_id[both]["request"] is False
    assert [s["name"] for s in doc["scenarios"]] == ["auth with pin", "gateway pay", "pin check"]

    leaf = client.get("/services/gateway/impact").json()
    assert [s["name"] for s in leaf["services"]] == ["gateway"]
    assert [s["id"] for s in leaf["scenarios"]] == [pay]


def test_impact_stops_at_the_depth_and_says_so(client):
    names = _chain(client, IMPACT_MAX_DEPTH + 3)
    doc = client.get(f"/services/{names[0]}/impact").json()
    assert [s["name"] for s in doc["services"]] == names[: IMPACT_MAX_DEPTH + 1]
    assert doc["truncated"] is True
    shallow = client.get(f"/services/{names[0]}/impact", params={"depth": 1}).json()
    assert [s["name"] for s in shallow["services"]] == names[:2] and shallow["truncated"]
    assert shallow["depth"] == 1
    # a request for more than the bound gets the bound
    assert client.get(f"/services/{names[0]}/impact", params={"depth": 99}).json()["depth"] == IMPACT_MAX_DEPTH
    whole = client.get(f"/services/{names[3]}/impact").json()
    assert [s["name"] for s in whole["services"]] == names[3:] and not whole["truncated"]
    only = client.get(f"/services/{names[0]}/impact", params={"depth": 0}).json()
    assert [s["name"] for s in only["services"]] == [names[0]] and only["truncated"]


def test_impact_survives_a_cycle(client):
    svc(client, "aa")
    svc(client, "bb", depends_on=["aa"])
    assert client.put("/services/aa", json={"depends_on": ["bb"]}).status_code == 200
    doc = client.get("/services/aa/impact").json()
    assert [(s["name"], s["depth"]) for s in doc["services"]] == [("aa", 0), ("bb", 1)]
    assert doc["truncated"] is False


def test_impact_takes_the_shortest_way_when_two_lead_to_a_service(client):
    svc(client, "core")
    svc(client, "mid", depends_on=["core"])
    svc(client, "edge", depends_on=["core", "mid"])
    doc = client.get("/services/core/impact").json()
    assert [(s["name"], s["depth"], s["through"]) for s in doc["services"]] == [
        ("core", 0, ""), ("edge", 1, "core"), ("mid", 1, "core"),
    ]


def test_impact_of_an_unknown_service_and_a_negative_depth(client):
    assert client.get("/services/ghost/impact").status_code == 404
    svc(client, "aa")
    assert client.get("/services/aa/impact", params={"depth": -1}).status_code == 400
    assert client.get("/services/aa/impact").json()["scenarios"] == []


def test_a_scenario_reached_only_through_a_call_is_marked(client):
    svc(client, "hsm")
    conn(client, "hsm_a", adapter="tcp", host="127.0.0.1", port=1500, service="hsm")
    inner = scenario(client, "inner", [action("s1", "hsm_a")])
    outer = scenario(client, "outer", [
        {"id": "c1", "kind": "call", "config": {"scenario_id": inner}},
    ])
    by_id = {s["id"]: s for s in client.get("/services/hsm/impact").json()["scenarios"]}
    assert by_id[inner]["via"] == "direct"
    assert by_id[outer]["via"] == "call"  # a forecast only (item 23)
