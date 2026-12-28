"""Go/No-Go sign-off: immutable snapshots, gates, baseline, approval trail."""
import os
import types

os.environ["DISABLE_SCHEDULER"] = "1"

import pytest  # noqa: E402

from orchestrator.api import main as m  # noqa: E402
from orchestrator.api.run_store import RunStore  # noqa: E402
from orchestrator.api.signoff_store import SignoffStore  # noqa: E402

PACK = {
    "id": "switch_settlement", "version": "1.0", "scheme": "generic",
    "label": "Switch & Settlement",
    "cases": [
        {"id": "c1", "requirement": "Auth settled", "priority": "P0",
         "scenario": {"name": "pack_auth_then_settled"}},
        {"id": "c2", "requirement": "Network echo", "priority": "P0",
         "scenario": {"name": "pack_network_echo"}},
    ],
}

POLICY = {"tiers": {"P0": 100}, "allowed_environments": ["staging"]}


def _req(sub="david", **claims):
    """A request carrying verified claims. With no extra claims it is a user
    token that holds the ``operator`` role."""
    auth = {"sub": sub, **(claims or {"roles": ["operator"]})}
    return types.SimpleNamespace(state=types.SimpleNamespace(auth=auth))


def _pass_summary():
    return {"scenarios": [
        {"name": "pack_auth_then_settled", "status": "passed",
         "steps": [{"step_id": "s1", "status": "passed", "assertions": []}]},
        {"name": "pack_network_echo", "status": "passed",
         "steps": [{"step_id": "s1", "status": "passed", "assertions": []}]},
    ]}


# -- store: immutability, approvals, baseline --------------------------------

def test_store_freezes_and_advances_baseline_on_go():
    store = SignoffStore(":memory:")
    doc = store.create({
        "run_id": "r1", "project": "p", "pack": "switch_settlement",
        "environment": "staging", "verdict": "GO", "gate_result": {},
        "provenance": {}, "content_hash": "sha256:x", "summary": {},
    })
    assert doc["frozen"] is True and doc["approvals"] == [] and doc["id"]
    # GO advanced the baseline for (project, pack, env)
    assert store.baseline_run(project="p", pack="switch_settlement",
                              environment="staging") == "r1"
    # a different env has no baseline
    assert store.baseline_run(project="p", pack="switch_settlement",
                              environment="prod") is None


def test_no_go_does_not_advance_baseline():
    store = SignoffStore(":memory:")
    store.create({
        "run_id": "r1", "project": "p", "pack": "k", "environment": "staging",
        "verdict": "NO_GO", "gate_result": {}, "provenance": {},
        "content_hash": "sha256:x", "summary": {},
    })
    assert store.baseline_run(project="p", pack="k", environment="staging") is None


def test_approval_trail_appends_without_touching_evidence():
    store = SignoffStore(":memory:")
    doc = store.create({"run_id": "r1", "verdict": "GO", "gate_result": {},
                        "provenance": {}, "content_hash": "sha256:abc", "summary": {}})
    before = doc["content_hash"]
    updated = store.add_approval(doc["id"], by="alice", note="ship it")
    assert len(updated["approvals"]) == 1
    assert updated["approvals"][0]["by"] == "alice"
    assert updated["content_hash"] == before  # evidence hash unchanged


def test_store_encrypts_secret_fields_at_rest(tmp_path):
    """With a SecretBox, secret-named fields are ciphertext on disk but plaintext
    when read back through the store."""
    pytest.importorskip("cryptography")
    from payprobe_common.crypto import SecretBox

    key = SecretBox.generate_key()
    path = str(tmp_path / "signoffs.json")
    store = SignoffStore(path, box=SecretBox(key))
    doc = store.create({
        "run_id": "r1", "verdict": "GO", "gate_result": {}, "provenance": {},
        "content_hash": "sha256:x",
        # a secret-named field nested in the frozen summary
        "summary": {"scenarios": [], "api_key": "super-secret-value"},
    })
    raw = (tmp_path / "signoffs.json").read_text()
    assert "super-secret-value" not in raw       # not stored in the clear
    assert "enc:v1:" in raw                       # tagged ciphertext present

    reopened = SignoffStore(path, box=SecretBox(key))
    got = reopened.get(doc["id"])
    assert got["summary"]["api_key"] == "super-secret-value"  # decrypts on read


def test_store_persists_to_disk(tmp_path):
    path = str(tmp_path / "signoffs.json")
    store = SignoffStore(path)
    doc = store.create({"run_id": "r1", "project": "p", "pack": "k",
                        "environment": "staging", "verdict": "GO",
                        "gate_result": {}, "provenance": {},
                        "content_hash": "sha256:x", "summary": {}})
    reopened = SignoffStore(path)
    assert reopened.get(doc["id"]) is not None
    assert reopened.baseline_run(project="p", pack="k", environment="staging") == "r1"


# -- endpoints ---------------------------------------------------------------

@pytest.fixture()
def app_module(monkeypatch):
    m.run_store = RunStore(":memory:")
    m.signoff_store = SignoffStore(":memory:")

    async def fake_get(url):
        assert url.endswith("/packs/switch_settlement")
        return PACK

    monkeypatch.setattr(m, "_http_get_json", fake_get)
    return m


def _finish(mod, run_id, summary, env="staging"):
    mod.run_store.create(run_id, env, 2)
    mod.run_store.finish(run_id, "passed", summary)


async def test_certify_full_pass_is_go_and_stamped(app_module):
    _finish(app_module, "rX", _pass_summary())
    body = m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p")
    snap = await app_module.certify_run("rX", body, _req())

    assert snap["verdict"] == "GO" and snap["gate_result"]["blocking"] == []
    assert snap["content_hash"].startswith("sha256:")
    assert snap["provenance"]["pack"] == {"id": "switch_settlement", "version": "1.0"}
    assert snap["created_by"] == "david"
    assert snap["frozen"] is True


async def test_certify_regression_vs_baseline_is_no_go(app_module):
    # first run: GO -> becomes the baseline
    _finish(app_module, "good", _pass_summary())
    await app_module.certify_run(
        "good", m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p"),
        _req())

    # second run: one P0 step now fails -> regression + tier fail
    broken = _pass_summary()
    broken["scenarios"][0]["status"] = "failed"
    broken["scenarios"][0]["steps"][0]["status"] = "failed"
    _finish(app_module, "bad", broken)

    snap = await app_module.certify_run(
        "bad", m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p"),
        _req())
    assert snap["verdict"] == "NO_GO"
    assert "regressions" in snap["gate_result"]["blocking"]
    assert "tier:P0" in snap["gate_result"]["blocking"]
    assert snap["provenance"]["baseline_run_id"] == "good"


async def test_certify_blocks_simulator_environment(app_module):
    _finish(app_module, "rMock", _pass_summary(), env="mock")
    snap = await app_module.certify_run(
        "rMock", m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p"),
        _req())
    assert snap["verdict"] == "NO_GO"
    assert "environment" in snap["gate_result"]["blocking"]


def test_resolved_endpoints_extracts_targets():
    env = {"adapters": {
        "issuer": {"host": "10.0.1.50", "port": 7000},
        "acquirer": {"target": "host.example:6000"},
        "grp": {"kind": "group"},  # no single host -> skipped
    }}
    eps = {e["target"]: e for e in m._resolved_endpoints(env)}
    assert eps["issuer"]["host"] == "10.0.1.50" and eps["issuer"]["port"] == 7000
    assert eps["acquirer"]["port"] == 6000
    assert "grp" not in eps


def test_signoff_endpoints_prefers_summary():
    detail = {"summary": {"endpoints": [{"target": "issuer", "host": "h", "port": 1}]}}
    assert m._signoff_endpoints(detail)[0]["target"] == "issuer"
    # falls back to run-level for older runs
    assert m._signoff_endpoints({"endpoints": [{"target": "x"}]})[0]["target"] == "x"
    assert m._signoff_endpoints({}) == []


async def test_certify_stamps_resolved_endpoints(app_module):
    _finish(app_module, "rX", {
        **_pass_summary(),
        "endpoints": [{"target": "issuer", "host": "10.0.1.50", "port": 7000}],
    })
    snap = await app_module.certify_run(
        "rX", m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p"),
        _req())
    assert snap["provenance"]["endpoints"] == [
        {"target": "issuer", "host": "10.0.1.50", "port": 7000}]


async def test_certify_unknown_run_404(app_module):
    with pytest.raises(m.HTTPException) as exc:
        await app_module.certify_run(
            "nope", m.CertifyRequest(pack="switch_settlement"), _req())
    assert exc.value.status_code == 404


async def test_approve_endpoint_appends_to_trail(app_module):
    _finish(app_module, "rX", _pass_summary())
    snap = await app_module.certify_run(
        "rX", m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p"),
        _req())
    updated = await app_module.approve_signoff(
        snap["id"], m.ApprovalRequest(decision="approved", note="lgtm"), _req("alice"))
    assert updated["approvals"][-1] == {
        **updated["approvals"][-1],
        "by": "alice", "decision": "approved", "note": "lgtm",
    }
    listed = await app_module.list_signoffs(project="p")
    assert any(s["id"] == snap["id"] for s in listed["signoffs"])


# -- who may approve (ADR-0021 phase 0 item 4) --------------------------------
# An approval is a person's decision. Before these tests the route recorded
# whoever called it: a viewer, the MCP service credential, an agent's token.


async def _signoff_id(app_module) -> str:
    _finish(app_module, "rX", _pass_summary())
    snap = await app_module.certify_run(
        "rX", m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p"),
        _req())
    return snap["id"]


@pytest.mark.parametrize("role", ["admin", "operator"])
async def test_approve_accepts_a_user_with_the_role(app_module, role):
    sid = await _signoff_id(app_module)
    doc = await app_module.approve_signoff(
        sid, m.ApprovalRequest(), _req("alice", roles=[role]))
    assert doc["approvals"][-1]["by"] == "alice"


@pytest.mark.parametrize("claims", [
    {"roles": ["viewer"]},                      # a user without the role
    {"roles": []},                              # a user with no role
    {"svc": "mcp-server"},                      # the MCP server's own JWT
    {"svc": "orchestrator"},                    # any platform service
    {"static": True},                           # the static API_TOKEN bearer
    {"roles": ["admin"], "act": {"agent": "plan-executor"}},  # an agent's token
], ids=["viewer", "no-role", "svc-mcp", "svc-orchestrator", "static", "on-behalf-of"])
async def test_approve_refuses_everyone_else(app_module, claims):
    from fastapi import HTTPException

    sid = await _signoff_id(app_module)
    with pytest.raises(HTTPException) as exc:
        await app_module.approve_signoff(
            sid, m.ApprovalRequest(), _req("mallory", **claims))
    assert exc.value.status_code == 403
    assert not app_module.signoff_store.get(sid).get("approvals")


async def test_approve_still_works_on_a_dev_stack(app_module):
    # no configured auth in a dev PAYPROBE_ENV: the documented dev behaviour
    sid = await _signoff_id(app_module)
    doc = await app_module.approve_signoff(
        sid, m.ApprovalRequest(), _req("dev", dev=True))
    assert doc["approvals"][-1]["by"] == "dev"


# -- agent verdicts on the snapshot (ADR-0010: shown, never counted) ---------

def _hb(hb_id, agent, result, status="done"):
    return {"id": hb_id, "agent": agent, "version": 1, "spec_sha256": "abc",
            "wake": "event", "status": status, "finished_at": "2026-09-23T17:00:00+00:00",
            "model": "fake", "result": result, "error": None}


def test_agent_verdict_annotation_is_pure_and_advisory():
    triage = '```json\n{"run_id": "r", "category": "assertion", "root_cause": "RC 05",' \
             ' "regression": false, "next_step": "check the switch",' \
             ' "regression_evidence": {"verdict": "first_run", "claimed": true}}\n```'
    observer = '{"findings": [{"severity": "warn", "subject": "r", "headline": "flaky"}]}'
    rows = [_hb("h1", "failure-triage", triage), _hb("h2", "observer", observer),
            _hb("h3", "reviewer", "plain prose"), _hb("h4", "observer", None, status="running")]
    ann = m._agent_verdict_annotation(rows, "run:r")
    assert ann["advisory"] is True and ann["counted_in_gate"] is False
    assert ann["in_content_hash"] is False and ann["available"] is True
    assert [v["agent"] for v in ann["verdicts"]] == ["failure-triage", "observer", "reviewer"]
    t = ann["verdicts"][0]["verdict"]
    assert t["category"] == "assertion" and t["regression"] is False
    assert t["regression_evidence"] == {"verdict": "first_run", "claimed": True}
    assert ann["verdicts"][1]["findings"] == [{"severity": "warn", "subject": "r", "headline": "flaky"}]
    assert ann["verdicts"][2]["text"] == "plain prose"
    # no rows at all: available False, the reason kept
    off = m._agent_verdict_annotation(None, "run:r", "agent-hub not configured")
    assert off["available"] is False and off["verdicts"] == [] and "not configured" in off["error"]


async def test_certify_freezes_agent_verdicts_outside_the_hash(app_module, monkeypatch):
    _finish(app_module, "rX", _pass_summary())
    body = m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p")
    # agent-hub off: the annotation says so, the snapshot is otherwise complete
    monkeypatch.setattr(m, "AGENT_HUB_API_URL", "")
    plain = await app_module.certify_run("rX", body, _req())
    av = plain["annotations"]["agent_verdicts"]
    assert av["available"] is False and av["verdicts"] == []

    # agent-hub answering: verdicts are attached, hash and verdict unchanged
    calls = []

    async def fake_get(url):
        calls.append(url)
        if url.endswith("/packs/switch_settlement"):
            return PACK
        if "/heartbeats?subject=run%3ArX" in url:
            return [{"id": "h1", "agent": "failure-triage", "status": "done"}]
        if url.endswith("/heartbeats/h1"):
            return _hb("h1", "failure-triage",
                       '{"run_id": "rX", "category": "environment", "regression": false}')
        raise AssertionError(url)

    monkeypatch.setattr(m, "_http_get_json", fake_get)
    monkeypatch.setattr(m, "AGENT_HUB_API_URL", "http://hub:8600")
    snap = await app_module.certify_run("rX", body, _req())
    av = snap["annotations"]["agent_verdicts"]
    assert av["available"] is True and av["subject"] == "run:rX"
    assert av["verdicts"][0]["verdict"]["category"] == "environment"
    assert snap["verdict"] == plain["verdict"] == "GO"
    # the annotation is not evidence: the hash is exactly summary + gates + provenance
    # (it differs from `plain` only because the first GO became the baseline)
    assert snap["content_hash"] == m._content_hash(
        summary=snap["summary"], gate_result=snap["gate_result"], prov=snap["provenance"])
    assert snap["provenance"]["baseline_run_id"] == "rX"
    assert any(u.startswith("http://hub:8600/heartbeats?subject=") for u in calls)
    # a stored snapshot carries it
    assert app_module.signoff_store.get(snap["id"])["annotations"]["agent_verdicts"]["available"]


async def test_certify_survives_an_unreachable_agent_hub(app_module, monkeypatch):
    _finish(app_module, "rX", _pass_summary())

    async def fake_get(url):
        if url.endswith("/packs/switch_settlement"):
            return PACK
        raise ConnectionError("agent-hub down")

    monkeypatch.setattr(m, "_http_get_json", fake_get)
    monkeypatch.setattr(m, "AGENT_HUB_API_URL", "http://hub:8600")
    snap = await app_module.certify_run(
        "rX", m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p"), _req())
    av = snap["annotations"]["agent_verdicts"]
    assert snap["verdict"] == "GO" and av["available"] is False
    assert "ConnectionError" in av["error"]


# -- certify needs a role too (owner decision 2b, 2026-12-26) -------------------------


@pytest.mark.parametrize("claims", [
    {"roles": ["viewer"]},
    {"roles": []},
])
async def test_certify_refuses_a_user_without_admin_or_operator(app_module, claims):
    _finish(app_module, "rX", _pass_summary())
    body = m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p")
    with pytest.raises(m.HTTPException) as exc:
        await app_module.certify_run("rX", body, _req("vera", **claims))
    assert exc.value.status_code == 403
    assert app_module.signoff_store.list() == []


@pytest.mark.parametrize("claims", [
    {"roles": ["admin"]},
    {"roles": ["operator"]},
    {"svc": "mcp-server"},  # a service may freeze a report; it can never approve one
    {"dev": True},
])
async def test_certify_accepts_admin_operator_and_services(app_module, claims):
    _finish(app_module, "rX", _pass_summary())
    body = m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p")
    snap = await app_module.certify_run("rX", body, _req("olga", **claims))
    assert snap["verdict"] == "GO"


# -- ADR-0022 Decision 45: the services a run covered and their builds ------------------

_STAMP = {
    "hsm": {"scenario_ids": ["a"], "build": None, "source": None,
            "set_by": None, "set_at": None},
    "switch": {"scenario_ids": ["a"], "build": "4.2.0", "source": "pipeline 811",
               "set_by": "anna", "set_at": "2026-12-28T09:00:00+00:00"},
}


async def test_a_signoff_names_the_services_and_the_builds_the_run_was_stamped_with(
        app_module, monkeypatch):
    app_module.run_store.create("rS", "staging", 2, services=_STAMP)
    app_module.run_store.finish("rS", "passed", _pass_summary())
    asked = []

    async def fake_get(url):
        asked.append(url)
        assert url.endswith("/packs/switch_settlement")  # the registry is not asked for a build
        return PACK

    monkeypatch.setattr(m, "_http_get_json", fake_get)
    body = m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p")
    snap = await app_module.certify_run("rS", body, _req())
    assert snap["provenance"]["services"] == [
        {"service": "hsm", "build": None, "source": None, "set_by": None, "set_at": None},
        {"service": "switch", "build": "4.2.0", "source": "pipeline 811",
         "set_by": "anna", "set_at": "2026-12-28T09:00:00+00:00"},
    ]
    assert snap["provenance"]["system_under_test"] is None  # two services, no single one
    assert snap["content_hash"] == m._content_hash(
        summary=snap["summary"], gate_result=snap["gate_result"], prov=snap["provenance"])
    html = m._signoff_html(app_module.signoff_store.get(snap["id"]))
    assert "switch: 4.2.0 (pipeline 811)" in html and "declared by anna" in html


async def test_a_run_of_one_service_with_a_build_names_the_system_under_test(app_module):
    app_module.run_store.create("r1", "staging", 2, services={"switch": _STAMP["switch"]})
    app_module.run_store.finish("r1", "passed", _pass_summary())
    body = m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p")
    snap = await app_module.certify_run("r1", body, _req())
    assert snap["provenance"]["system_under_test"] == {
        "build": "4.2.0", "source": "pipeline 811"}

    # the same evidence judged on another build is another hash
    other = {"switch": {**_STAMP["switch"], "build": "4.2.1"}}
    app_module.run_store.create("r2", "staging", 2, services=other)
    app_module.run_store.finish("r2", "passed", _pass_summary())
    snap2 = await app_module.certify_run("r2", body, _req())
    assert snap2["provenance"]["system_under_test"]["build"] == "4.2.1"


async def test_a_run_that_covered_no_service_keeps_an_empty_list(app_module):
    _finish(app_module, "rN", _pass_summary())
    body = m.CertifyRequest(pack="switch_settlement", policy=POLICY, project="p")
    snap = await app_module.certify_run("rN", body, _req())
    assert snap["provenance"]["services"] == []
    assert snap["provenance"]["system_under_test"] is None


def test_a_signoff_stored_before_the_services_list_still_reads(tmp_path):
    """A sign-off frozen before phase 5 has no ``services`` in its provenance.
    It is read back unchanged, its hash is the stored one and the report
    renders."""
    from fastapi.testclient import TestClient

    path = tmp_path / "signoffs.json"
    old_prov = {
        "run_id": "r-old", "scenario_versions": {"auth": None}, "pack": None,
        "environment": "staging", "endpoints": [], "system_under_test": None,
        "triggered_by": "david", "started_at": None, "completed_at": None,
        "baseline_run_id": None,
        "playground_traffic": {"total": 0, "by_simulator": {}, "window": None},
        "fixtures": {"before": {}, "after": {}},
    }
    old_hash = m._content_hash(summary={}, gate_result={"verdict": "GO"}, prov=old_prov)
    first = SignoffStore(str(path))
    made = first.create({
        "run_id": "r-old", "project": "p", "pack": "switch_settlement",
        "environment": "staging", "verdict": "GO", "gate_result": {"verdict": "GO"},
        "provenance": old_prov, "content_hash": old_hash, "summary": {},
    })
    again = SignoffStore(str(path))  # a restart on the new release
    doc = again.get(made["id"])
    assert doc["provenance"] == old_prov and "services" not in doc["provenance"]
    assert doc["content_hash"] == old_hash
    assert doc["content_hash"] == m._content_hash(
        summary=doc["summary"], gate_result=doc["gate_result"], prov=doc["provenance"])
    before = m.signoff_store
    m.signoff_store = again
    try:
        with TestClient(m.app) as c:
            assert c.get(f"/signoffs/{made['id']}").json()["content_hash"] == old_hash
            html = c.get(f"/signoffs/{made['id']}/html")
            assert html.status_code == 200 and "Services covered" not in html.text
    finally:
        m.signoff_store = before
