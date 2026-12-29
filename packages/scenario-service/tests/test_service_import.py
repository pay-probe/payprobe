"""Many services in one file (ADR-0022 phase 6, Decisions 51 to 57).

``POST /services/import`` plans by default and writes with ``apply=true``;
one bad entry blocks the batch. ``GET /export/services`` writes the file the
import reads.
"""
from __future__ import annotations

import json
import os

os.environ["DATABASE_URL"] = ":memory:"

import pytest
from fastapi.testclient import TestClient

from api.main import app
from api.service_import import KIND, MAX_ENTRIES, VERSION, export_document, run_import
from api.service_store import BuildDraft, ServiceDraft, ServiceStore

PREFIX = "imp-"


def file_of(*entries, **top) -> dict:
    return {"kind": KIND, "version": VERSION, "services": list(entries), **top}


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c
        # leave the shared registry as it was found
        for _ in range(3):  # dependents first: a few passes untie any order
            for name in c.app.state.services.names():
                if name.startswith(PREFIX) or name in ("import", "export"):
                    c.delete(f"/services/{name}")


def post(client, document, **params):
    return client.post("/services/import", content=json.dumps(document), params=params)


def actions(result: dict) -> dict[str, str]:
    return {e["name"]: e["action"] for e in result["entries"]}


# -- the store: one batch, all or nothing ----------------------------------------------


def test_a_dry_run_writes_nothing(tmp_path):
    path = tmp_path / "services.json"
    store = ServiceStore(str(path))
    before = store.revision
    result = run_import(store, file_of({"name": "card-switch"}, {"name": "hsm"}))
    assert result.dry_run and not result.applied
    assert actions(result.model_dump()) == {"card-switch": "create", "hsm": "create"}
    assert store.names() == [] and store.revision == before and not path.exists()


def test_apply_writes_the_batch_in_one_save(tmp_path):
    path = tmp_path / "services.json"
    store = ServiceStore(str(path))
    result = run_import(
        store, file_of({"name": "card-switch", "owner": "switching"}, {"name": "hsm"}),
        apply=True)
    assert result.applied and not result.dry_run
    assert store.revision == 1, "one save, so the coverage index is rebuilt once"
    doc = json.loads(path.read_text())
    assert doc["format"] == 1 and sorted(doc["services"]) == ["card-switch", "hsm"]
    # the stored document is the one POST /services writes
    other = ServiceStore(":memory:")
    made = other.create("card-switch", ServiceDraft(owner="switching")).model_dump()
    stored = store.get("card-switch").model_dump()
    for key in ("created_at", "updated_at"):
        assert stored.pop(key) and made.pop(key)
    assert stored == made


def test_the_dry_run_says_what_apply_then_does():
    store = ServiceStore(":memory:")
    store.create("hsm", ServiceDraft(owner="security"))
    document = file_of(
        {"name": "hsm", "owner": "crypto"}, {"name": "card-switch", "depends_on": ["hsm"]},
        {"name": "fraud"})
    planned = run_import(store, document, on_conflict="replace")
    applied = run_import(store, document, on_conflict="replace", apply=True)
    assert planned.entries == applied.entries and planned.counts == applied.counts
    assert applied.applied and store.get("hsm").owner == "crypto"


def test_entries_may_name_each_other_in_any_order_and_in_a_cycle():
    store = ServiceStore(":memory:")
    document = file_of(
        {"name": "card-switch", "depends_on": ["hsm"]},      # names a later entry
        {"name": "hsm", "depends_on": ["card-switch"]},      # and the cycle back
    )
    result = run_import(store, document, apply=True)
    assert result.applied and result.blocked == 0
    assert store.get("card-switch").depends_on == ["hsm"]
    assert store.get("hsm").depends_on == ["card-switch"]


def test_a_dependency_may_be_a_service_the_registry_already_holds():
    store = ServiceStore(":memory:")
    store.create("hsm", ServiceDraft())
    result = run_import(store, file_of({"name": "card-switch", "depends_on": ["hsm"]}), apply=True)
    assert result.applied and store.dependents("hsm") == ["card-switch"]


def test_one_bad_entry_means_nothing_is_written():
    store = ServiceStore(":memory:")
    document = file_of(
        {"name": "card-switch"}, {"name": "fraud", "depends_on": ["nobody"]}, {"name": "hsm"})
    result = run_import(store, document, apply=True)
    assert not result.applied and result.blocked == 1
    assert actions(result.model_dump()) == {
        "card-switch": "create", "fraud": "invalid", "hsm": "create"}
    problem = result.entries[1].problems[0]
    assert problem.field == "depends_on" and "nobody" in problem.message
    assert store.names() == [] and store.revision == 0


def test_a_service_cannot_depend_on_itself_in_a_file():
    store = ServiceStore(":memory:")
    result = run_import(store, file_of({"name": "hsm", "depends_on": ["hsm"]}), apply=True)
    assert not result.applied and "itself" in result.entries[0].problems[0].message


def test_a_dependency_on_a_refused_entry_is_reported_once():
    """The refused entry carries the reason; the one that names it does not
    also say "unknown"."""
    store = ServiceStore(":memory:")
    document = file_of(
        {"name": "fraud", "tier": "gold"}, {"name": "card-switch", "depends_on": ["fraud"]})
    result = run_import(store, document, apply=True)
    assert actions(result.model_dump()) == {"fraud": "invalid", "card-switch": "create"}
    assert not result.applied and store.names() == []


def test_the_same_name_twice_refuses_both_entries():
    store = ServiceStore(":memory:")
    result = run_import(
        store, file_of({"name": "hsm", "owner": "a"}, {"name": "x1"}, {"name": "hsm"}),
        apply=True)
    assert [e.action for e in result.entries] == ["invalid", "create", "invalid"]
    assert "services[0], services[2]" in result.entries[0].problems[0].message
    assert store.names() == []


# -- a name that is registered ---------------------------------------------------------


def _registered() -> ServiceStore:
    store = ServiceStore(":memory:")
    store.create("hsm", ServiceDraft(owner="security", tier="critical", tags=["pci"]))
    return store


def test_the_same_fields_again_are_unchanged_under_every_policy():
    document = file_of({"name": "hsm", "owner": "security", "tier": "critical", "tags": ["pci"]})
    for policy in ("fail", "skip", "replace"):
        store = _registered()
        revision, stamp = store.revision, store.get("hsm").updated_at
        result = run_import(store, document, on_conflict=policy, apply=True)
        assert result.applied and actions(result.model_dump()) == {"hsm": "unchanged"}
        assert store.revision == revision and store.get("hsm").updated_at == stamp


def test_other_fields_are_a_conflict_by_default_and_name_what_differs():
    store = _registered()
    result = run_import(store, file_of({"name": "hsm", "owner": "crypto"}, {"name": "fraud"}),
                        apply=True)
    assert not result.applied and result.counts["conflict"] == 1
    # the file leaves tier and tags out: they would go back to the defaults
    assert result.entries[0].changes == ["owner", "tier", "tags"]
    assert store.names() == ["hsm"] and store.get("hsm").owner == "security"


def test_skip_keeps_the_registered_record_and_creates_the_rest():
    store = _registered()
    result = run_import(store, file_of({"name": "hsm", "owner": "crypto"}, {"name": "fraud"}),
                        on_conflict="skip", apply=True)
    assert result.applied and actions(result.model_dump()) == {"hsm": "skip", "fraud": "create"}
    assert store.get("hsm").owner == "security" and store.exists("fraud")


def test_replace_overwrites_the_fields_and_keeps_builds_and_the_creation_time():
    store = _registered()
    store.set_build("hsm", "uat", BuildDraft(version="1.5.0"), "pipeline")
    created = store.get("hsm").created_at
    result = run_import(store, file_of({"name": "hsm", "owner": "crypto"}),
                        on_conflict="replace", apply=True)
    assert result.applied and actions(result.model_dump()) == {"hsm": "replace"}
    after = store.get("hsm")
    assert after.owner == "crypto" and after.tier == "standard" and after.tags == []
    assert after.builds["uat"].version == "1.5.0" and after.builds["uat"].set_by == "pipeline"
    assert after.created_at == created


def test_the_write_applies_the_rule_to_the_registry_as_it_is_then():
    """The write plans again. A change since the dry run stops it only when
    it makes an entry a conflict or invalid; under ``replace`` and ``skip``
    the rule is applied to what the registry holds at that moment, and the
    answer says what was done."""
    document = file_of({"name": "hsm", "owner": "security", "tier": "critical", "tags": ["pci"]},
                       {"name": "fraud", "owner": "risk"})
    store = _registered()
    reviewed = run_import(store, document, on_conflict="replace")
    assert actions(reviewed.model_dump()) == {"hsm": "unchanged", "fraud": "create"}
    store.update("hsm", ServiceDraft(owner="somebody else"))      # edited meanwhile
    applied = run_import(store, document, on_conflict="replace", apply=True)
    assert applied.applied
    assert actions(applied.model_dump()) == {"hsm": "replace", "fraud": "create"}
    assert store.get("hsm").owner == "security"

    store = _registered()
    document = file_of({"name": "fraud", "owner": "risk"})
    planned = run_import(store, document, on_conflict="skip")
    assert actions(planned.model_dump()) == {"fraud": "create"}
    store.create("fraud", ServiceDraft(owner="somebody else"))    # registered meanwhile
    applied = run_import(store, document, on_conflict="skip", apply=True)
    assert applied.applied and actions(applied.model_dump()) == {"fraud": "skip"}
    assert store.get("fraud").owner == "somebody else"

    # under the default rule the same change stops the write
    blocked = run_import(store, document, apply=True)
    assert not blocked.applied and actions(blocked.model_dump()) == {"fraud": "conflict"}


def test_an_import_never_deletes_a_service_the_file_leaves_out():
    store = _registered()
    run_import(store, file_of({"name": "fraud"}), on_conflict="replace", apply=True)
    assert store.names() == ["fraud", "hsm"]


# -- the file ---------------------------------------------------------------------------


@pytest.mark.parametrize("document, says", [
    ([{"name": "hsm"}], "JSON object"),
    ({"version": 1, "services": []}, '"kind"'),
    ({"kind": "payprobe.message-formats", "version": 1, "services": []}, '"kind"'),
    ({"kind": KIND, "services": []}, '"version"'),
    ({"kind": KIND, "version": True, "services": []}, '"version"'),
    ({"kind": KIND, "version": VERSION + 1, "services": []}, "newer release"),
    ({"kind": KIND, "version": 1, "services": {"hsm": {}}}, "must be a list"),
    ({"kind": KIND, "version": 1, "services": [], "builds": {}}, "may not hold"),
])
def test_a_body_that_is_not_a_services_file_is_a_422(client, document, says):
    r = post(client, document, apply="true")
    assert r.status_code == 422 and says in r.json()["detail"], r.text


def test_a_body_that_is_not_json_is_a_422(client):
    for body in (b"", b"   ", b"{not json", b"\xff\xfe", b"[" * 200_000):
        r = client.post("/services/import", content=body)
        assert r.status_code == 422, r.text


def test_more_entries_than_the_bound_are_refused_whole(client):
    document = file_of(*({"name": f"{PREFIX}{i}"} for i in range(MAX_ENTRIES + 1)))
    r = post(client, document, apply="true")
    assert r.status_code == 422 and str(MAX_ENTRIES) in r.json()["detail"]
    assert not [n for n in client.app.state.services.names() if n.startswith(PREFIX)]


def test_an_entry_is_held_to_the_rules_of_a_service_record(client):
    document = file_of(
        {"name": "Bad_Name"},
        {"name": f"{PREFIX}tier", "tier": "gold"},
        {"name": f"{PREFIX}key", "address": "10.0.0.1"},
        {"title": "no name"},
        "text",
    )
    r = post(client, document)
    assert r.status_code == 200
    body = r.json()
    assert body["counts"]["invalid"] == 5 and body["blocked"] == 5 and not body["applied"]
    fields = [[p["field"] for p in e["problems"]] for e in body["entries"]]
    assert fields == [["name"], ["tier"], ["address"], ["name"], [""]]
    assert body["entries"][2]["problems"][0]["message"] == "not a field of a service"


def test_keys_of_other_answers_are_refused_with_where_they_belong(client):
    document = file_of({
        "name": f"{PREFIX}hsm", "builds": {"uat": {"version": "1"}}, "connections": ["hsm-prod"],
        "created_at": "2026-12-29T00:00:00+00:00",
    })
    problems = {p["field"]: p["message"] for p in post(client, document).json()["entries"][0]["problems"]}
    assert "PUT /services/{name}/builds/{environment}" in problems["builds"]
    assert "connection" in problems["connections"]
    assert problems["created_at"] == "the registry sets it"


def test_a_refused_entry_is_not_echoed_back(client):
    """A link is refused because it carries a password: the answer must not
    repeat it."""
    document = file_of({
        "name": f"{PREFIX}hsm",
        "links": [{"label": "repo", "url": "https://deploy:CANARY-s3cret@git.example/hsm"}],
    })
    for params in ({}, {"apply": "true"}):
        r = post(client, document, **params)
        assert "CANARY" not in r.text and "deploy" not in r.text, r.text
    assert r.status_code == 422
    assert r.json()["detail"]["entries"][0]["problems"][0]["field"] == "links.0.url"


# -- the route --------------------------------------------------------------------------


def test_the_route_plans_by_default_and_writes_with_apply(client):
    document = file_of(
        {"name": f"{PREFIX}switch", "title": "Card switch", "depends_on": [f"{PREFIX}hsm"]},
        {"name": f"{PREFIX}hsm", "tier": "critical"},
    )
    planned = post(client, document)
    assert planned.status_code == 200
    assert planned.json()["dry_run"] and not planned.json()["applied"]
    assert client.get(f"/services/{PREFIX}switch").status_code == 404

    applied = post(client, document, apply="true")
    assert applied.status_code == 200 and applied.json()["applied"]
    assert applied.json()["counts"]["create"] == 2
    detail = client.get(f"/services/{PREFIX}hsm").json()
    assert detail["tier"] == "critical"
    assert [s["name"] for s in detail["used_by"]] == [f"{PREFIX}switch"]

    again = post(client, document, apply="true")
    assert again.status_code == 200 and again.json()["counts"]["unchanged"] == 2


def test_a_blocked_apply_is_a_409_for_conflicts_and_a_422_for_a_bad_entry(client):
    assert post(client, file_of({"name": f"{PREFIX}hsm", "owner": "security"}),
                apply="true").status_code == 200
    conflict = post(client, file_of({"name": f"{PREFIX}hsm", "owner": "crypto"},
                                    {"name": f"{PREFIX}new"}), apply="true")
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["counts"]["conflict"] == 1
    assert client.get(f"/services/{PREFIX}new").status_code == 404
    assert client.get(f"/services/{PREFIX}hsm").json()["owner"] == "security"

    both = post(client, file_of({"name": f"{PREFIX}hsm", "owner": "crypto"},
                                {"name": f"{PREFIX}bad", "tier": "gold"}), apply="true")
    assert both.status_code == 422 and both.json()["detail"]["blocked"] == 2

    replaced = post(client, file_of({"name": f"{PREFIX}hsm", "owner": "crypto"}),
                    apply="true", on_conflict="replace")
    assert replaced.status_code == 200
    assert client.get(f"/services/{PREFIX}hsm").json()["owner"] == "crypto"
    assert post(client, file_of(), on_conflict="merge").status_code == 422


def test_a_service_named_import_or_export_keeps_its_own_routes(client):
    """``import`` and ``export`` are legal names. The import is a POST, and no
    POST exists on a service; the export lives outside ``/services/``."""
    for name in ("import", "export"):
        assert client.post("/services", json={"name": name, "owner": "batch"}).status_code == 201
        assert client.get(f"/services/{name}").json()["owner"] == "batch"
        assert client.put(f"/services/{name}", json={"owner": "files"}).status_code == 200
        assert client.get(f"/services/{name}/impact").status_code == 200
    names = [s["name"] for s in client.get("/export/services").json()["services"]]
    assert "import" in names and "export" in names
    for name in ("import", "export"):
        assert client.delete(f"/services/{name}").status_code == 204


def test_an_import_touches_no_connection_and_rebuilds_the_index_once(client):
    state = client.app.state
    conns, before = state.connections.revision, state.services.revision
    r = post(client, file_of({"name": f"{PREFIX}a1"}, {"name": f"{PREFIX}a2"}), apply="true")
    assert r.status_code == 200
    assert state.connections.revision == conns and state.services.revision == before + 1
    assert client.get("/services").status_code == 200


# -- export -----------------------------------------------------------------------------


def test_the_export_is_the_file_the_import_reads(client, tmp_path):
    post(client, file_of(
        {"name": f"{PREFIX}switch", "title": "Card switch", "owner": "switching",
         "contact": "#switch", "tier": "critical", "lifecycle": "active", "tags": ["pci"],
         "links": [{"label": "runbook", "url": "https://wiki.example/switch"}],
         "depends_on": [f"{PREFIX}hsm"], "description": "Routes authorisations."},
        {"name": f"{PREFIX}hsm"}), apply="true")
    r = client.get("/export/services")
    assert r.status_code == 200
    assert r.headers["content-disposition"] == 'attachment; filename="payprobe-services.json"'
    document = r.json()
    assert document["kind"] == KIND and document["version"] == VERSION
    names = [s["name"] for s in document["services"]]
    assert names == sorted(names)
    entry = next(s for s in document["services"] if s["name"] == f"{PREFIX}switch")
    assert set(entry) == {"name", *ServiceDraft.model_fields}

    # the same registry: nothing to do
    same = post(client, document, apply="true")
    assert same.status_code == 200
    assert same.json()["counts"]["unchanged"] == same.json()["total"] == len(names)

    # another, empty registry: the same records
    other = ServiceStore(str(tmp_path / "services.json"))
    assert run_import(other, document, apply=True).applied
    assert export_document(other.list()) == document


def test_the_export_carries_no_build_and_no_timestamp(client):
    name = f"{PREFIX}built"
    env = "import-uat"
    assert client.put(f"/environments/{env}", json={"name": "UAT", "adapters": {}}).status_code == 200
    try:
        post(client, file_of({"name": name}), apply="true")
        assert client.put(f"/services/{name}/builds/{env}",
                          json={"version": "9.9.9-CANARY"}).status_code == 200
        text = client.get("/export/services").text
        assert "CANARY" not in text and "created_at" not in text and "builds" not in text
    finally:
        client.delete(f"/services/{name}/builds/{env}")
        client.delete(f"/environments/{env}")


def test_a_file_above_the_request_limit_is_a_413(client):
    from api.main import MAX_BODY_BYTES

    r = client.post("/services/import", content=b" " * (MAX_BODY_BYTES + 1))
    assert r.status_code == 413
