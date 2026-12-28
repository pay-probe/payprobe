"""Provenance + content-hash tests."""
from report_service import provenance, content_hash


def _detail():
    return {
        "id": "run-1", "environment": "staging",
        "started_at": "2026-06-28T10:00:00", "completed_at": "2026-06-28T10:01:00",
        "summary": {"scenarios": [
            {"scenario_id": "auth", "name": "auth", "version": "v4", "status": "passed"},
            {"scenario_id": "refund", "name": "refund", "status": "passed"},
        ]},
    }


def _ctx():
    return {
        "pack": {"id": "visa-base1", "version": "2.1"},
        "endpoints": [{"target": "issuer", "host": "10.0.1.50", "port": 7000}],
        "system_under_test": {"build": "abcd123", "source": "git"},
        "triggered_by": "david@example.com",
        "baseline_run_id": "7af3beef",
    }


def test_provenance_captures_context_and_versions():
    prov = provenance(_detail(), _ctx())
    assert prov["run_id"] == "run-1"
    assert prov["environment"] == "staging"
    assert prov["scenario_versions"] == {"auth": "v4", "refund": None}
    assert prov["pack"] == {"id": "visa-base1", "version": "2.1"}
    assert prov["baseline_run_id"] == "7af3beef"
    assert prov["endpoints"][0]["host"] == "10.0.1.50"


def test_provenance_stable_shape_without_ctx():
    prov = provenance(_detail())
    # absent fields are recorded as None / [] rather than omitted
    assert prov["pack"] is None
    assert prov["system_under_test"] is None
    assert prov["endpoints"] == []
    # ADR-0007: playground contamination defaults to an empty (stable) shape
    assert prov["playground_traffic"] == {
        "total": 0, "by_simulator": {}, "window": None}
    assert set(prov) == {
        "run_id", "scenario_versions", "pack", "environment", "endpoints",
        "system_under_test", "triggered_by", "started_at", "completed_at",
        "baseline_run_id", "playground_traffic", "fixtures", "services",
    }
    assert prov["services"] == []
    assert prov["fixtures"] == {"before": {}, "after": {}}


def test_provenance_records_playground_contamination():
    prov = provenance(_detail(), {"playground_traffic": {
        "total": 3, "by_simulator": {"visa-sim": 3},
        "window": {"from": "t0", "to": "t1"}}})
    assert prov["playground_traffic"]["total"] == 3
    assert prov["playground_traffic"]["by_simulator"] == {"visa-sim": 3}


def test_content_hash_is_stable_and_prefixed():
    detail = _detail()
    prov = provenance(detail, _ctx())
    gate = {"verdict": "GO", "gates": [], "blocking": []}
    h1 = content_hash(summary=detail["summary"], gate_result=gate, prov=prov)
    h2 = content_hash(summary=detail["summary"], gate_result=gate, prov=prov)
    assert h1 == h2                       # deterministic
    assert h1.startswith("sha256:")


def test_content_hash_is_order_independent():
    """Key order in the inputs must not change the hash (canonical form)."""
    detail = _detail()
    prov = provenance(detail, _ctx())
    gate_a = {"verdict": "GO", "gates": [], "blocking": []}
    gate_b = {"blocking": [], "gates": [], "verdict": "GO"}
    assert content_hash(summary=detail["summary"], gate_result=gate_a, prov=prov) == \
        content_hash(summary=detail["summary"], gate_result=gate_b, prov=prov)


def test_content_hash_changes_on_tamper():
    detail = _detail()
    prov = provenance(detail, _ctx())
    gate = {"verdict": "GO", "gates": [], "blocking": []}
    base = content_hash(summary=detail["summary"], gate_result=gate, prov=prov)

    tampered_gate = {"verdict": "NO_GO", "gates": [], "blocking": ["tier:P0"]}
    assert content_hash(summary=detail["summary"], gate_result=tampered_gate, prov=prov) != base

    tampered_summary = {"scenarios": []}
    assert content_hash(summary=tampered_summary, gate_result=gate, prov=prov) != base


# -- ADR-0022 Decision 45: the services a run covered and their builds ---------------


def _stamped(stamp: dict) -> dict:
    return {**_detail(), "services": stamp}


def test_provenance_lists_the_covered_services_with_their_builds():
    prov = provenance(_stamped({
        "switch": {"scenario_ids": ["auth"], "build": "4.2.0", "source": "pipeline 811",
                   "set_by": "anna", "set_at": "2026-12-28T09:00:00+00:00"},
        "hsm": {"scenario_ids": ["auth"], "build": None, "source": None,
                "set_by": None, "set_at": None},
    }))
    assert prov["services"] == [
        {"service": "hsm", "build": None, "source": None, "set_by": None, "set_at": None},
        {"service": "switch", "build": "4.2.0", "source": "pipeline 811",
         "set_by": "anna", "set_at": "2026-12-28T09:00:00+00:00"},
    ]
    # two services: no single system under test, though only one has a build
    assert prov["system_under_test"] is None


def test_two_covered_services_name_no_system_under_test_whichever_has_the_build():
    build = {"scenario_ids": ["auth"], "build": "4.2.0", "source": "pipeline 811",
             "set_by": "anna", "set_at": "t"}
    none = {"scenario_ids": ["auth"], "build": None, "source": None, "set_by": None, "set_at": None}
    # the first by name has the build, then both have one
    assert provenance(_stamped({"acquirer": build, "switch": none}))["system_under_test"] is None
    assert provenance(_stamped({"acquirer": build, "switch": build}))["system_under_test"] is None


def test_one_covered_service_with_a_build_is_the_system_under_test():
    prov = provenance(_stamped({
        "switch": {"scenario_ids": ["auth"], "build": "4.2.0", "source": "pipeline 811",
                   "set_by": "anna", "set_at": "t"}}))
    assert prov["system_under_test"] == {"build": "4.2.0", "source": "pipeline 811"}
    assert [s["service"] for s in prov["services"]] == ["switch"]


def test_one_covered_service_without_a_build_names_no_system_under_test():
    prov = provenance(_stamped({"switch": {"scenario_ids": ["auth"], "build": None}}))
    assert prov["system_under_test"] is None
    assert prov["services"] == [
        {"service": "switch", "build": None, "source": None, "set_by": None, "set_at": None}]


def test_a_stamp_from_before_the_builds_still_reads():
    # phase 2 wrote three keys; a run stored then is certified today
    prov = provenance(_stamped({"switch": {"scenario_ids": ["a"], "build": None, "source": None}}))
    assert prov["services"][0] == {
        "service": "switch", "build": None, "source": None, "set_by": None, "set_at": None}
    assert provenance({**_detail(), "services": None})["services"] == []
    assert provenance({**_detail(), "services": {}})["services"] == []


def test_what_the_caller_states_as_system_under_test_wins():
    prov = provenance(
        _stamped({"switch": {"scenario_ids": ["a"], "build": "4.2.0", "source": "ci"}}),
        {"system_under_test": {"build": "manual", "source": "note"}})
    assert prov["system_under_test"] == {"build": "manual", "source": "note"}


def test_the_build_is_part_of_the_hash():
    def hashed(build):
        prov = provenance(_stamped({"switch": {"scenario_ids": ["a"], "build": build}}))
        return content_hash(summary={}, gate_result={}, prov=prov)
    assert hashed("4.2.0") != hashed("4.2.1")
    assert hashed("4.2.0") == hashed("4.2.0")
