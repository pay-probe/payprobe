"""The store of the security module: authorisation records, security runs and
an append-only audit whose rows form a hash chain (ADR-0021 Decisions 2, 7, 8
and 21).

Two pieces of state have no table of their own. They are the last matching
audit row, so neither can change without leaving a row behind:

* the stop latch (``stop_all`` until ``resume``);
* the class of an environment (``class_changed``).
"""

import sqlite3
import threading

import pytest

from orchestrator.api.security.store import SecurityStore, StoreError

ALICE = {"sub": "alice", "roles": ["operator"]}
BOB = {"sub": "bob", "roles": ["security"]}


def record_doc(**over):
    doc = {
        "name": "UAT switch",
        "owner": "payments team",
        "environment": "uat",
        "targets": [{"scheme": "tcp", "host": "127.0.0.1", "port": 8583}],
        "techniques": [],
        "test_card_ranges": [],
        "not_before": "2026-12-26T00:00:00Z",
        "not_after": "2027-01-10T00:00:00Z",
        "limits": {"max_rps": 10, "max_requests": 100, "max_duration_s": 60},
    }
    doc.update(over)
    return doc


@pytest.fixture
def store():
    return SecurityStore(":memory:")


# -- a fresh installation --------------------------------------------------------


def test_a_fresh_store_is_empty(store):
    assert store.list_records() == []
    assert store.list_runs() == []
    assert store.audit_rows() == []
    assert store.stopped() is None
    assert store.environment_class("uat") is None
    assert store.verify() == {"ok": True, "rows": 0, "head": ""}


# -- records --------------------------------------------------------------------


def test_a_record_starts_as_a_draft_and_the_creation_is_audited(store):
    rec = store.create_record(record_doc(), ALICE)
    assert rec["status"] == "draft" and rec["created_by"] == "alice"
    assert rec["content_hash"] is None and rec["approved_by"] is None
    assert store.get_record(rec["id"])["name"] == "UAT switch"
    (row,) = store.audit_rows()
    assert row["action"] == "record_created" and row["actor"] == "alice"
    assert row["object"] == f"record:{rec['id']}" and row["roles"] == ["operator"]


def test_approval_freezes_the_record_with_its_hash(store):
    rec = store.create_record(record_doc(), ALICE)
    frozen = {**record_doc(), "targets": [
        {"scheme": "tcp", "host": "127.0.0.1", "port": 8583, "addresses": ["127.0.0.1"]}]}
    out = store.approve_record(rec["id"], frozen, BOB, detail={"self_approved": False})
    assert out["status"] == "approved" and out["approved_by"] == "bob"
    assert len(out["content_hash"]) == 64
    assert out["targets"][0]["addresses"] == ["127.0.0.1"]
    row = store.audit_rows()[0]
    assert row["action"] == "record_approved" and row["object_hash"] == out["content_hash"]


def test_an_approved_record_cannot_be_approved_or_changed_again(store):
    rec = store.create_record(record_doc(), ALICE)
    store.approve_record(rec["id"], record_doc(), BOB)
    with pytest.raises(StoreError) as exc:
        store.approve_record(rec["id"], record_doc(name="other"), BOB)
    assert exc.value.status == 409
    # not through the store, and not behind its back either
    with pytest.raises(sqlite3.DatabaseError):
        store._db.execute(
            "UPDATE security_records SET doc = '{}' WHERE id = ?", (rec["id"],))
    assert store.get_record(rec["id"])["name"] == "UAT switch"


def test_the_stored_hash_is_the_hash_of_the_stored_content(store):
    rec = store.create_record(record_doc(), ALICE)
    out = store.approve_record(rec["id"], record_doc(), BOB)
    assert store.record_hash_ok(out) is True
    tampered = {**out, "targets": [{"scheme": "tcp", "host": "prod.bank", "port": 1}]}
    assert store.record_hash_ok(tampered) is False


def test_revoke_works_on_a_draft_and_on_an_approved_record_and_is_final(store):
    draft = store.create_record(record_doc(), ALICE)
    assert store.revoke_record(draft["id"], ALICE)["status"] == "revoked"
    approved = store.create_record(record_doc(), ALICE)
    store.approve_record(approved["id"], record_doc(), BOB)
    out = store.revoke_record(approved["id"], BOB)
    assert out["status"] == "revoked" and out["revoked_by"] == "bob"
    with pytest.raises(StoreError):
        store.revoke_record(approved["id"], BOB)
    with pytest.raises(StoreError):
        store.approve_record(draft["id"], record_doc(), BOB)
    assert [r["action"] for r in store.audit_rows()][:2] == ["record_revoked", "record_approved"]


def test_an_unknown_record_is_a_404(store):
    with pytest.raises(StoreError) as exc:
        store.revoke_record("nope", ALICE)
    assert exc.value.status == 404
    assert store.get_record("nope") is None


# -- the audit chain -----------------------------------------------------------


def test_every_row_hashes_the_one_before_it(store):
    for i in range(5):
        store.audit(ALICE, "note", f"thing:{i}", detail={"i": i})
    rows = store.audit_rows()
    assert [r["seq"] for r in rows] == [5, 4, 3, 2, 1]  # newest first
    oldest_first = rows[::-1]
    assert oldest_first[0]["prev_hash"] == ""
    for prev, row in zip(oldest_first, oldest_first[1:]):
        assert row["prev_hash"] == prev["row_hash"]
    assert store.verify() == {"ok": True, "rows": 5, "head": rows[0]["row_hash"]}


def test_the_store_has_no_way_to_change_or_remove_an_audit_row(store):
    store.audit(ALICE, "note", "thing:1")
    for sql in (
        "UPDATE security_audit SET actor = 'mallory' WHERE seq = 1",
        "DELETE FROM security_audit WHERE seq = 1",
    ):
        with pytest.raises(sqlite3.DatabaseError):
            store._db.execute(sql)
    assert not [n for n in dir(store) if "delete" in n.lower() or "update_audit" in n.lower()]


def test_verify_finds_a_row_changed_behind_the_store(tmp_path):
    path = str(tmp_path / "security.db")
    store = SecurityStore(path)
    for i in range(4):
        store.audit(ALICE, "note", f"thing:{i}")
    assert store.verify()["ok"] is True
    # somebody edits the file with the triggers dropped
    raw = sqlite3.connect(path)
    raw.execute("DROP TRIGGER security_audit_no_update")
    raw.execute("UPDATE security_audit SET detail = '{\"i\": 99}' WHERE seq = 2")
    raw.commit()
    raw.close()
    result = SecurityStore(path).verify()
    assert result["ok"] is False and result["broken_at"] == 2


def test_verify_finds_a_row_removed_from_the_middle(tmp_path):
    path = str(tmp_path / "security.db")
    store = SecurityStore(path)
    for i in range(4):
        store.audit(ALICE, "note", f"thing:{i}")
    raw = sqlite3.connect(path)
    raw.execute("DROP TRIGGER security_audit_no_delete")
    raw.execute("DELETE FROM security_audit WHERE seq = 2")
    raw.commit()
    raw.close()
    result = SecurityStore(path).verify()
    assert result["ok"] is False and result["broken_at"] == 3


def test_concurrent_appends_keep_one_unbroken_chain(tmp_path):
    path = str(tmp_path / "security.db")
    stores = [SecurityStore(path) for _ in range(3)]  # three replicas, one file

    def work(s, n):
        for i in range(20):
            s.audit(ALICE, "note", f"t{n}:{i}")

    threads = [threading.Thread(target=work, args=(s, n)) for n, s in enumerate(stores)]
    threads += [threading.Thread(target=work, args=(stores[0], 9))]  # and two threads on one
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    result = stores[1].verify()
    assert result["ok"] is True and result["rows"] == 80


def test_the_audit_survives_a_restart(tmp_path):
    path = str(tmp_path / "security.db")
    SecurityStore(path).audit(ALICE, "note", "thing:1")
    again = SecurityStore(path)
    again.audit(BOB, "note", "thing:2")
    assert again.verify() == {"ok": True, "rows": 2, "head": again.audit_rows()[0]["row_hash"]}


def test_audit_rows_page_backwards(store):
    for i in range(7):
        store.audit(ALICE, "note", f"thing:{i}")
    first = store.audit_rows(limit=3)
    assert [r["seq"] for r in first] == [7, 6, 5]
    assert [r["seq"] for r in store.audit_rows(limit=3, before=first[-1]["seq"])] == [4, 3, 2]


def test_the_actor_of_a_dev_stack_is_marked(store):
    store.audit({"sub": "dev", "dev": True}, "note", "thing:1", untrusted="PAYPROBE_ENV is dev")
    row = store.audit_rows()[0]
    assert row["detail"]["dev"] is True and "PAYPROBE_ENV" in row["detail"]["untrusted"]


# -- the stop latch -----------------------------------------------------------


def test_stop_all_latches_until_a_resume_and_survives_a_restart(tmp_path):
    path = str(tmp_path / "security.db")
    store = SecurityStore(path)
    assert store.stopped() is None
    store.stop_all(ALICE)
    latch = SecurityStore(path).stopped()
    assert latch["by"] == "alice" and latch["seq"] == 1
    store.resume(BOB)
    assert SecurityStore(path).stopped() is None
    assert [r["action"] for r in store.audit_rows()] == ["resume", "stop_all"]


# -- runs -----------------------------------------------------------------------


def _approved(store):
    """An approved record on an environment that is classified test."""
    store.set_environment_class("uat", "test", "uid-1", {"sub": "root", "roles": ["admin"]})
    rec = store.create_record(record_doc(), ALICE)
    return store.approve_record(rec["id"], {**record_doc(), "environment_uid": "uid-1"}, BOB)


def test_a_run_is_not_recorded_when_its_record_was_revoked_meanwhile(store):
    rec = _approved(store)           # what the start path read
    store.revoke_record(rec["id"], BOB)
    with pytest.raises(StoreError) as exc:
        store.add_run("run-1", "functional", rec, ALICE, scope_hash="s" * 64)
    assert exc.value.status == 403 and "revoked" in str(exc.value)
    assert store.list_runs() == [] and store.audit_rows()[0]["action"] == "record_revoked"


@pytest.mark.parametrize("cls, uid", [("production", "uid-1"), (None, "uid-1"), ("test", "uid-2")])
def test_a_run_is_not_recorded_when_the_class_changed_meanwhile(store, cls, uid):
    rec = _approved(store)
    store.set_environment_class("uat", cls, uid, {"sub": "root", "roles": ["admin"]})
    with pytest.raises(StoreError) as exc:
        store.add_run("run-1", "functional", rec, ALICE, scope_hash="s" * 64)
    assert exc.value.status == 403 and "not classified test" in str(exc.value)
    assert store.list_runs() == []


def test_a_run_is_not_recorded_under_a_record_that_is_not_the_stored_one(store):
    rec = _approved(store)
    forged = {**rec, "content_hash": "0" * 64}
    with pytest.raises(StoreError) as exc:
        store.add_run("run-1", "functional", forged, ALICE, scope_hash="s" * 64)
    assert exc.value.status == 403 and store.list_runs() == []


def test_a_run_is_recorded_with_its_kind_and_the_start_is_audited(store):
    rec = _approved(store)
    store.add_run("run-1", "functional", rec, {"sub": "carol", "roles": ["operator"]},
                  scope_hash="s" * 64, detail={"scenarios": ["sc-1"]})
    (run,) = store.list_runs()
    assert run["id"] == "run-1" and run["kind"] == "functional" and run["status"] == "running"
    assert run["record_id"] == rec["id"] and run["started_by"] == "carol"
    assert store.audit_rows()[0]["action"] == "run_started"
    assert store.running_runs() == [run]


def test_a_start_after_stop_all_is_refused_inside_the_same_transaction(store):
    rec = _approved(store)
    store.stop_all(ALICE)
    with pytest.raises(StoreError) as exc:
        store.add_run("run-1", "functional", rec, ALICE, scope_hash="s" * 64)
    assert exc.value.status == 409
    assert store.list_runs() == []
    assert store.audit_rows()[0]["action"] == "stop_all"  # no run_started row


def test_stop_all_returns_the_runs_it_has_to_stop_and_marks_them(store):
    rec = _approved(store)
    store.add_run("run-1", "functional", rec, ALICE, scope_hash="s" * 64)
    store.add_run("run-2", "functional", rec, ALICE, scope_hash="s" * 64)
    store.finish_run("run-2", "completed")
    to_stop = store.stop_all(BOB)
    assert [r["id"] for r in to_stop] == ["run-1"]
    runs = {r["id"]: r for r in store.list_runs()}
    assert runs["run-1"]["status"] == "stopped" and runs["run-1"]["stop_reason"] == "stop_all"
    assert runs["run-2"]["status"] == "completed"
    assert store.running_runs() == []


def test_a_finished_run_keeps_the_reason_it_stopped(store):
    rec = _approved(store)
    store.add_run("run-1", "functional", rec, ALICE, scope_hash="s" * 64)
    store.finish_run("run-1", "stopped", "card_out_of_range")
    run = store.get_run("run-1")
    assert run["status"] == "stopped" and run["stop_reason"] == "card_out_of_range"
    # a run that was stopped is not turned back into completed by a late finish
    store.finish_run("run-1", "completed")
    assert store.get_run("run-1")["status"] == "stopped"


def test_stopping_one_run_is_audited(store):
    rec = _approved(store)
    store.add_run("run-1", "functional", rec, ALICE, scope_hash="s" * 64)
    assert store.stop_run("run-1", BOB)["status"] == "stopped"
    assert store.audit_rows()[0]["action"] == "run_stopped"
    with pytest.raises(StoreError) as exc:
        store.stop_run("nope", BOB)
    assert exc.value.status == 404


# -- the class of an environment -------------------------------------------------


def test_the_class_is_the_last_class_change_for_that_registry_identity(store):
    admin = {"sub": "root", "roles": ["admin"]}
    assert store.environment_class("uat") is None
    store.set_environment_class("uat", "test", "uid-1", admin)
    got = store.environment_class("uat")
    assert got["classification"] == "test" and got["registry_uid"] == "uid-1"
    assert got["by"] == "root"
    store.set_environment_class("uat", "production", "uid-1", admin)
    assert store.environment_class("uat")["classification"] == "production"
    store.set_environment_class("uat", None, "uid-1", admin)
    assert store.environment_class("uat")["classification"] is None
    assert store.environment_class("other") is None
    assert [r["action"] for r in store.audit_rows()] == ["class_changed"] * 3


def test_only_the_three_values_are_a_class(store):
    with pytest.raises(StoreError) as exc:
        store.set_environment_class("uat", "staging", "uid-1", ALICE)
    assert exc.value.status == 400
    assert store.audit_rows() == []
