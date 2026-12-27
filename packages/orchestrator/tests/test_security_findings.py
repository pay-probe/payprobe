"""The findings ledger and the security gate (ADR-0021 phase 2).

A security run leaves findings. A finding opens when a control was not
enforced, becomes fixed when a later run proves it is, or accepted when a
person accepts the risk for a window; it reopens if a run sees it again. The
gate turns that ledger into a Go/No-Go and checks each finding's hash. No
attack runs here: these are the store and the gate only.
"""
from __future__ import annotations

import sqlite3

import pytest
from report_service.gates import (
    finding_content_hash,
    finding_id,
    security_gate,
    verify_content_hash,
)

from orchestrator.api.security.store import SecurityStore, StoreError


def _store() -> SecurityStore:
    return SecurityStore(":memory:")


def _open(store: SecurityStore, *, run="run1", check="mac_tamper", case="tampered_mac",
          env="uat", target="tcp://127.0.0.1:8583", severity="high", title="t",
          detail=None, fix="Verify the MAC.") -> dict:
    return store.record_finding(
        run_id=run, record_id="rec1", environment=env, check=check, case=case,
        severity=severity, title=title, detail=detail or {"host": target}, fix=fix,
        target=target)


def test_a_finding_opens_with_an_audit_row_and_a_hash_that_verifies():
    s = _store()
    f = _open(s)
    assert f["status"] == "open"
    assert f["id"] == finding_id("uat", "mac_tamper", "tampered_mac", "tcp://127.0.0.1:8583")
    assert f["first_run"] == "run1" and f["fixed_by_run"] is None
    assert verify_content_hash(f) and s.finding_hash_ok(f)
    actions = [r["action"] for r in s.audit_rows()]
    assert "finding_opened" in actions
    assert s.verify()["ok"]


def test_the_same_weakness_in_a_later_run_updates_the_one_finding():
    s = _store()
    _open(s, run="run1")
    again = _open(s, run="run2")
    assert again["first_run"] == "run1" and again["last_run"] == "run2"
    assert len(s.list_findings()) == 1
    # no second "opened" row: the finding was already open
    assert [r["action"] for r in s.audit_rows()].count("finding_opened") == 1


def test_a_passing_retest_fixes_the_finding_and_a_later_failure_reopens_it():
    s = _store()
    _open(s, run="run1")
    fixed = s.resolve_finding(run_id="run2", environment="uat", check="mac_tamper",
                              case="tampered_mac", target="tcp://127.0.0.1:8583")
    assert fixed["status"] == "fixed" and fixed["fixed_by_run"] == "run2"
    assert verify_content_hash(fixed)
    assert "finding_fixed" in [r["action"] for r in s.audit_rows()]
    # the control breaks again in a third run
    reopened = _open(s, run="run3")
    assert reopened["status"] == "open" and reopened["fixed_by_run"] is None
    assert "finding_reopened" in [r["action"] for r in s.audit_rows()]


def test_resolving_a_weakness_that_was_never_found_does_nothing():
    s = _store()
    assert s.resolve_finding(run_id="r", environment="uat", check="mac_tamper",
                             case="tampered_mac", target="x") is None
    assert s.list_findings() == []


def test_accept_moves_open_to_accepted_and_refuses_a_non_open_finding():
    s = _store()
    f = _open(s)
    person = {"sub": "sec-user", "roles": ["security"]}
    accepted = s.accept_finding(f["id"], person, "known, fix in Q2", "2099-01-01T00:00:00Z")
    assert accepted["status"] == "accepted" and accepted["accepted_by"] == "sec-user"
    assert verify_content_hash(accepted)
    assert "finding_accepted" in [r["action"] for r in s.audit_rows()]
    with pytest.raises(StoreError):
        s.accept_finding(f["id"], person, "again", "2099-01-01T00:00:00Z")


def test_a_finding_is_never_deleted():
    s = _store()
    f = _open(s)
    with pytest.raises(sqlite3.IntegrityError):
        s._db.execute("DELETE FROM security_findings WHERE id = ?", (f["id"],))


def test_a_card_number_or_pin_never_lands_in_a_finding():
    # a check builds detail in typed fields; the field-aware redactor removes
    # the sensitive ones and masks a card number by value
    s = _store()
    f = _open(
        s,
        title="pan 4111111111111111 declined",
        detail={"pin_block": "0123456789ABCDEF", "cvv": "737",
                "pan": "4111111111111111", "host": "sim"},
    )
    blob = str(f["title"]) + str(f["detail"])
    for secret in ("4111111111111111", "0123456789ABCDEF", "737"):
        assert secret not in blob
    # and not in the audit either
    assert "4111111111111111" not in str(s.audit_rows())
    assert f["detail"]["host"] == "sim"  # non-sensitive fields survive


def test_the_gate_blocks_on_open_and_expired_but_passes_on_fixed_and_live():
    s = _store()
    now = "2026-12-27T00:00:00Z"

    openf = _open(s, env="a", target="t1")
    assert security_gate([openf], now=now)["verdict"] == "NO_GO"

    s.resolve_finding(run_id="r2", environment="a", check="mac_tamper",
                      case="tampered_mac", target="t1")
    fixedf = s.get_finding(openf["id"])
    assert security_gate([fixedf], now=now)["verdict"] == "GO"

    openf2 = _open(s, env="b", target="t2")
    person = {"sub": "sec", "roles": ["security"]}
    live = s.accept_finding(openf2["id"], person, "ok", "2027-06-01T00:00:00Z")
    assert security_gate([live], now=now)["verdict"] == "GO"

    openf3 = _open(s, env="c", target="t3")
    expired = s.accept_finding(openf3["id"], person, "ok", "2026-01-01T00:00:00Z")
    g = security_gate([expired], now=now)
    assert g["verdict"] == "NO_GO" and g["counts"]["expired"] == 1


def test_the_gate_refuses_a_finding_whose_status_was_changed_outside_the_store():
    s = _store()
    f = _open(s)
    tampered = {**f, "status": "fixed"}  # status moved without a new hash
    assert not verify_content_hash(tampered)
    g = security_gate([tampered], now="2026-12-27T00:00:00Z")
    assert g["verdict"] == "NO_GO" and "security:integrity" in g["blocking"]


def test_an_empty_run_is_a_go():
    assert security_gate([], now="2026-12-27T00:00:00Z")["verdict"] == "GO"


def test_the_content_hash_is_computed_the_same_way_in_the_store_and_the_gate():
    s = _store()
    f = _open(s)
    assert f["content_hash"] == finding_content_hash(f)
