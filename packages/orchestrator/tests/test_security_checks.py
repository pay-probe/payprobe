"""ADR-0021 phase 2: deriving findings from a finished security run's summary.

The worker emits, per scenario, a ``security_checks`` list of structured
verdicts. ``derive_findings`` turns ``unsafe`` into an open finding and ``safe``
into a resolved one, using the orchestrator-side catalog for the words. These
tests drive it with synthetic summaries, so no attack code runs.
"""

from __future__ import annotations

import pytest

from orchestrator.api.security.checks import CHECKS, derive_findings
from orchestrator.api.security.store import SecurityStore

ENV = "acme-test"
REC = "rec-1"


@pytest.fixture()
def store() -> SecurityStore:
    return SecurityStore(":memory:")


def _summary(*checks: dict, fixtures: dict | None = None) -> dict:
    out: dict = {"status": "completed", "scenarios": [
        {"scenario_id": "s1", "name": "s1", "status": "failed",
         "steps": [], "security_checks": list(checks)},
    ]}
    if fixtures is not None:
        out["fixtures"] = fixtures
    return out


def _entry(check: str, case: str, verdict: str, **detail) -> dict:
    return {"check": check, "case": case, "verdict": verdict,
            "target": detail.pop("target", "tcp://host:9000"), "detail": detail}


def test_an_unsafe_verdict_opens_a_finding(store: SecurityStore):
    tally = derive_findings(
        store, "run-1", ENV, REC,
        _summary(_entry("mac_tamper", "verify", "unsafe", observed="accepted")),
    )
    assert tally == {"opened": 1, "resolved": 0, "skipped": 0}
    findings = store.list_findings(environment=ENV)
    assert len(findings) == 1
    f = findings[0]
    assert f["check"] == "mac_tamper"
    assert f["status"] == "open"
    assert f["severity"] == CHECKS["mac_tamper"].severity == "critical"
    assert f["title"] == CHECKS["mac_tamper"].title
    assert f["fix"] == CHECKS["mac_tamper"].fix


def test_a_safe_verdict_on_a_later_run_resolves_the_finding(store: SecurityStore):
    derive_findings(store, "run-1", ENV, REC,
                    _summary(_entry("mac_tamper", "verify", "unsafe")))
    assert store.list_findings(environment=ENV, status="open")
    # a retest: the control is now enforced
    tally = derive_findings(store, "run-2", ENV, REC,
                            _summary(_entry("mac_tamper", "verify", "safe")))
    assert tally["resolved"] == 1
    assert not store.list_findings(environment=ENV, status="open")
    fixed = store.list_findings(environment=ENV, status="fixed")
    assert len(fixed) == 1
    assert fixed[0]["fixed_by_run"] == "run-2"


def test_a_safe_verdict_with_no_prior_finding_opens_nothing(store: SecurityStore):
    tally = derive_findings(store, "run-1", ENV, REC,
                            _summary(_entry("webhook_forgery", "unsigned", "safe")))
    assert tally == {"opened": 0, "resolved": 1, "skipped": 0}
    # resolve_finding with no prior row is a no-op: no ledger row is created
    assert store.list_findings(environment=ENV) == []


def test_an_error_verdict_changes_nothing(store: SecurityStore):
    derive_findings(store, "run-1", ENV, REC,
                    _summary(_entry("data_leak", "echo", "unsafe")))
    tally = derive_findings(store, "run-2", ENV, REC,
                            _summary(_entry("data_leak", "echo", "error")))
    assert tally["skipped"] == 1
    # the open finding is untouched by an inconclusive run
    assert store.list_findings(environment=ENV, status="open")


def test_an_unknown_check_is_skipped_not_recorded(store: SecurityStore):
    tally = derive_findings(store, "run-1", ENV, REC,
                            _summary(_entry("no_such_check", "x", "unsafe")))
    assert tally == {"opened": 0, "resolved": 0, "skipped": 1}
    assert store.list_findings(environment=ENV) == []


def test_checks_in_fixtures_are_counted(store: SecurityStore):
    summary = {"status": "completed", "scenarios": [],
               "fixtures": {"before": [
                   {"scenario_id": "f", "name": "f", "status": "passed", "steps": [],
                    "security_checks": [_entry("cross_tenant", "read", "unsafe")]}]}}
    tally = derive_findings(store, "run-1", ENV, REC, summary)
    assert tally["opened"] == 1


def test_a_bad_entry_does_not_lose_the_rest(store: SecurityStore):
    # one entry with a missing case is ignored by _entries; the good one lands
    summary = _summary(
        {"check": "mac_tamper", "verdict": "unsafe"},  # no case -> dropped
        _entry("webhook_forgery", "unsigned", "unsafe"),
    )
    tally = derive_findings(store, "run-1", ENV, REC, summary)
    assert tally["opened"] == 1
    assert {f["check"] for f in store.list_findings(environment=ENV)} == {"webhook_forgery"}


def test_no_summary_is_harmless(store: SecurityStore):
    assert derive_findings(store, "run-1", ENV, REC, None) == {
        "opened": 0, "resolved": 0, "skipped": 0}
    assert derive_findings(store, "run-1", ENV, REC, {}) == {
        "opened": 0, "resolved": 0, "skipped": 0}


def test_detail_with_a_card_is_redacted_in_the_finding(store: SecurityStore):
    # the worker already field-redacts, but a finding is a permanent row, so the
    # store redacts again. A PAN in a typed field is masked; a PIN block removed.
    derive_findings(
        store, "run-1", ENV, REC,
        _summary(_entry("data_leak", "echo", "unsafe",
                        pan="4111111111111111", pin_block="0123456789ABCDEF")),
    )
    f = store.list_findings(environment=ENV)[0]
    import json

    blob = json.dumps(f)
    assert "4111111111111111" not in blob
    assert "0123456789ABCDEF" not in blob
