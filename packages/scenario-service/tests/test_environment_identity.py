"""An environment record has an identity the registry gives it, and a class
it can never claim (ADR-0021 phase 1 item 5).

The class of an environment (``test`` or ``production``) is not stored in
the environment document. It lives in the security module's audit chain,
bound to ``registry_uid``: an id this store makes when a record is created
and that no caller can choose. A record that was deleted and made again, a
clone, a rename and a seeded file therefore all start with no class.
"""

import json

from api.environment_store import EnvironmentDraft, EnvironmentStore


def _draft(**kw):
    return EnvironmentDraft(**kw)


def test_a_new_environment_gets_an_identity():
    s = EnvironmentStore(":memory:")
    env = s.upsert("uat", _draft(adapters={"sw": {"host": "h", "port": 1}}))
    uid = env.model_dump()["registry_uid"]
    assert isinstance(uid, str) and len(uid) == 32
    assert s.get_config("uat")["registry_uid"] == uid


def test_an_update_keeps_the_identity_whatever_the_caller_sends():
    s = EnvironmentStore(":memory:")
    uid = s.upsert("uat", _draft()).model_dump()["registry_uid"]
    again = s.upsert("uat", _draft(description="edited"))
    assert again.model_dump()["registry_uid"] == uid
    forged = s.upsert("uat", _draft(registry_uid="f" * 32))
    assert forged.model_dump()["registry_uid"] == uid


def test_a_caller_cannot_choose_the_identity_of_a_new_environment():
    s = EnvironmentStore(":memory:")
    uid = s.upsert("uat", _draft()).model_dump()["registry_uid"]
    other = s.upsert("uat-2", _draft(registry_uid=uid))
    assert other.model_dump()["registry_uid"] != uid


def test_delete_and_create_again_under_the_same_name_is_a_new_identity():
    s = EnvironmentStore(":memory:")
    uid = s.upsert("uat", _draft()).model_dump()["registry_uid"]
    s.delete("uat")
    assert s.upsert("uat", _draft()).model_dump()["registry_uid"] != uid


def test_a_clone_is_a_new_identity():
    s = EnvironmentStore(":memory:")
    src = s.upsert("uat", _draft(adapters={"sw": {"host": "h", "port": 1}}))
    # the portal clones by saving the source document under a new name
    doc = src.model_dump()
    doc.pop("key")
    clone = s.upsert("uat-copy", EnvironmentDraft(**doc))
    assert clone.model_dump()["registry_uid"] != doc["registry_uid"]


def test_a_document_cannot_carry_a_class():
    """The ordinary save drops ``classification`` without an error: the
    portal's editor sends back every top-level key it read."""
    s = EnvironmentStore(":memory:")
    env = s.upsert("uat", _draft(classification="test", adapters={}))
    assert "classification" not in env.model_dump()
    assert "classification" not in s.get_config("uat")


def test_a_seeded_file_that_claims_a_class_is_stored_without_it(tmp_path):
    (tmp_path / "prod-like.json").write_text(
        json.dumps({"name": "Prod like", "classification": "test", "registry_uid": "a" * 32,
                    "adapters": {}})
    )
    s = EnvironmentStore(":memory:")
    assert s.seed_from_dir(tmp_path) == 1
    cfg = s.get_config("prod-like")
    assert "classification" not in cfg
    assert cfg["registry_uid"] != "a" * 32 and len(cfg["registry_uid"]) == 32


def test_environments_stored_before_this_version_get_an_identity_on_load(tmp_path):
    path = tmp_path / "environments.json"
    path.write_text(json.dumps({"environments": {
        "old": {"name": "old", "adapters": {}, "classification": "test"},
    }}))
    s = EnvironmentStore(str(path))
    uid = s.get_config("old")["registry_uid"]
    assert len(uid) == 32
    assert "classification" not in s.get_config("old")
    # and it is persisted: a restart does not make a new one
    assert EnvironmentStore(str(path)).get_config("old")["registry_uid"] == uid


# -- through the API: what the security module reads (ADR-0021 item 9) -----------

import os  # noqa: E402

os.environ["DATABASE_URL"] = ":memory:"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import main as service  # noqa: E402


@pytest.fixture()
def client():
    with TestClient(service.app) as c:
        yield c
        c.delete("/environments/sec-identity")


def test_every_route_that_returns_an_environment_returns_its_identity(client):
    """The orchestrator binds a class to ``registry_uid``. A route that
    dropped the field would turn every classify, approve and start into a
    502 on a real stack."""
    saved = client.put("/environments/sec-identity", json={"name": "SIT", "adapters": {}}).json()
    uid = saved["registry_uid"]
    assert uid and len(uid) >= 16
    assert client.get("/environments/sec-identity").json()["registry_uid"] == uid
    assert client.get("/material/environments/sec-identity").json()["registry_uid"] == uid
    for path in ("/environments", "/material/environments"):
        listed = {e["key"]: e for e in client.get(path).json()}
        assert listed["sec-identity"]["registry_uid"] == uid, path


def test_a_save_through_the_api_cannot_set_the_identity_or_a_class(client):
    first = client.put("/environments/sec-identity", json={"name": "SIT", "adapters": {}}).json()
    body = {"name": "SIT", "adapters": {}, "registry_uid": "chosen-by-caller",
            "classification": "test"}
    again = client.put("/environments/sec-identity", json=body).json()
    assert again["registry_uid"] == first["registry_uid"]
    assert "classification" not in again
    stored = client.get("/material/environments/sec-identity").json()
    assert stored["registry_uid"] == first["registry_uid"] and "classification" not in stored


def test_a_fresh_start_with_the_example_seeds_has_no_class_and_no_test_card_range(client):
    """A fresh installation stays empty for the security module, also with
    the repository's example directories mounted as seeds (the default)."""
    from pathlib import Path

    assert Path(service.ENV_SEED_DIR).is_dir() and Path(service.SEED_DIR).is_dir()
    seeded = client.get("/material/environments").json()
    # the seeds did run. Only files that are in git are named here:
    # examples/environments/production*.json is ignored, so CI does not have it
    assert {"mock", "payshield-sim"} <= {e["key"] for e in seeded}
    assert all("classification" not in e for e in seeded)
    assert all(e.get("registry_uid") for e in seeded)
    assert client.get("/test-data/bin-ranges").json() == []
    # no seeder reads examples/security
    seed_dirs = (service.SEED_DIR, service.ENV_SEED_DIR, service.CONN_SEED_DIR)
    assert not any("security" in str(p) for p in seed_dirs)
