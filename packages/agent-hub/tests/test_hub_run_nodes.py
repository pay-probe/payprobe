"""``run`` nodes (ADR-0020): the engine starts a platform run below a human
gate, waits for the verdict, and stops what it started.

Each test names one promise of the ADR: the verdict is data a condition can
route on; the request the approver saw is the request that is sent; a run
node cannot be published without a gate on every path; inline documents are
refused; a timeout or a cancel stops the engine's own platform run and no
other; a restart re-attaches and never starts twice.
"""

import time

import pytest
from agent_hub import runs
from agent_hub.engine import Engine
from agent_hub.llm import FakeLLMBackend
from agent_hub.models import WorkflowSpec
from agent_hub.validate import validate_workflow_spec
from hub_testkit import FakeBackend, agent_spec
from pydantic import ValidationError

from payprobe_common.rest_backend import RestBackend

# -- helpers -----------------------------------------------------------------------------


class PlatformBackend(FakeBackend):
    """FakeBackend plus the four engine-only platform ops. ``script`` is the
    list of details ``get_run`` / ``get_load_run`` hand out, one per poll; the
    last entry repeats."""

    def __init__(self, script=None, start_error=None) -> None:
        super().__init__()
        self.script = list(script or [{"status": "passed"}])
        self.start_error = start_error
        self.started: list[tuple[str, dict]] = []
        self.stopped: list[tuple[str, str]] = []
        self.polls = 0

    def _start(self, kind, spec):
        if self.start_error:
            raise RuntimeError(self.start_error)
        self.started.append((kind, spec))
        return {"run_id": f"p-{len(self.started)}", "status": "pending"}

    def start_run(self, spec):
        return self._start("scenario_run", spec)

    def start_load_run(self, spec):
        return self._start("load_run", spec)

    def _get(self, run_id):
        self.polls += 1
        detail = self.script[0] if len(self.script) == 1 else self.script.pop(0)
        return None if detail is None else {"id": run_id, **detail}

    def get_run(self, run_id):
        return self._get(run_id)

    def get_load_run(self, run_id):
        return self._get(run_id)

    def cancel_run(self, run_id):
        self.stopped.append(("scenario_run", run_id))
        return {"id": run_id, "status": "cancelling"}

    def stop_load_run(self, run_id):
        self.stopped.append(("load_run", run_id))
        return {"run_id": run_id, "status": "stopping"}


def _publish(client, kind, name, spec, expect=200):
    r = client.post(f"/{kind}s", json={"name": name, "spec": spec})
    assert r.status_code == 201, r.text
    r = client.post(f"/{kind}s/{name}/versions/1/publish")
    assert r.status_code == expect, r.text
    return r


def _wait_run(client, run_id, until=("done", "failed", "cancelled", "rejected"), t=8.0):
    t0 = time.time()
    while time.time() - t0 < t:
        run = client.get(f"/runs/{run_id}").json()
        if run["status"] in until:
            return run
        time.sleep(0.02)
    raise AssertionError(f"run never reached {until}: {run['status']} {run['node_states']}")


def _wait_node(client, run_id, node, status, t=8.0):
    t0 = time.time()
    while time.time() - t0 < t:
        run = client.get(f"/runs/{run_id}").json()
        if run["node_states"][node]["status"] == status:
            return run
        time.sleep(0.02)
    raise AssertionError(f"node {node} never {status}: {run['node_states'][node]}")


def _wire(client, backend, by_role=None):
    def factory(spec):
        make = (by_role or {}).get(spec.role)
        assert make is not None, f"no fake LLM for role {spec.role!r}"
        return make()

    client.app.state.backend_factory = lambda token: backend
    client.app.state.llm_factory = factory
    client.app.state.engine.retry_s = 0.02  # poll fast; production waits 5 s


def _approve(client, run_id):
    ap = client.get(f"/approvals?run={run_id}").json()[0]
    r = client.post(f"/approvals/{ap['id']}/decide", json={"decision": "approved"})
    assert r.status_code == 200, r.text
    return ap


def _gated_run(kind="scenario_run", request=None, extra_nodes=(), extra_edges=()):
    request = request or {"scenario_ids": ["scn-1"], "environment_name": "${inputs.env}"}
    return {
        "inputs": {"env": "environment name"},
        "nodes": [
            {"id": "gate", "type": "approval", "roles": ["admin"]},
            {"id": "regress", "type": "run", "kind": kind, "request": request},
            *extra_nodes,
        ],
        "edges": [{"from": "gate", "to": "regress"}, *extra_edges]
        or [{"from": "gate", "to": "regress"}],
    }


def _problems(spec: dict, agents=None):
    return validate_workflow_spec(WorkflowSpec.model_validate(spec), (agents or {}).get)


# -- the verdict is data ---------------------------------------------------------------


def test_run_node_waits_for_the_verdict_and_a_condition_routes_on_it(client):
    _publish(client, "agent", "triage", agent_spec(role="Triage"))
    wf = _gated_run(
        extra_nodes=[
            {"id": "green", "type": "condition", "expr": "${regress.passed} == true"},
            {
                "id": "why",
                "type": "agent_task",
                "agent": "triage",
                "input": {"run_id": "${regress.run_id}"},
            },
        ],
        extra_edges=[
            {"from": "regress", "to": "green"},
            {"from": "green", "to": "why", "when": "false"},
            {"from": "green", "to": "end", "when": "true"},
            {"from": "why", "to": "end"},
        ],
    )
    _publish(client, "workflow", "nightly", wf)
    be = PlatformBackend(
        script=[
            {"status": "pending"},
            {"status": "running"},
            {
                "status": "failed",
                "environment": "uat",
                # the orchestrator's stored summary: scenarios with their steps
                "summary": {
                    "status": "failed",
                    "run_id": "p-1",
                    "phases": {},
                    "endpoints": {},
                    "scenarios": [
                        {"scenario_id": "scn-1", "name": "auth", "status": "passed", "steps": []},
                        {
                            "scenario_id": "scn-2",
                            "name": "reversal",
                            "status": "failed",
                            "steps": [{"id": "send", "status": "failed", "raw_log": "x" * 5000}],
                        },
                    ],
                },
            },
        ]
    )
    _wire(client, be, {"Triage": lambda: FakeLLMBackend(final='{"category": "timeout"}')})

    run_id = client.post("/workflows/nightly/run", json={"inputs": {"env": "uat"}}).json()["id"]
    assert be.started == []  # nothing starts before a human decides
    ap = _approve(client, run_id)
    # the inbox showed exactly what would run
    assert ap["context"]["runs"] == [
        {
            "node": "regress",
            "kind": "scenario_run",
            "request": {"scenario_ids": ["scn-1"], "environment_name": "uat"},
        }
    ]
    run = _wait_run(client, run_id)
    assert run["status"] == "done", run
    assert be.started == [("scenario_run", {"scenario_ids": ["scn-1"], "environment_name": "uat"})]
    assert be.polls >= 3
    res = run["results"]["regress"]
    # a red run is a result, not a failed node
    assert run["node_states"]["regress"]["status"] == "done"
    assert (res["run_id"], res["status"], res["passed"]) == ("p-1", "failed", False)
    # the headline, not the report: counts and which scenarios were not green
    assert res["summary"] == {
        "status": "failed",
        "total": 2,
        "passed": 1,
        "not_passed": 1,
        "not_passed_scenarios": [{"scenario_id": "scn-2", "name": "reversal", "status": "failed"}],
    }
    # the false branch ran, with the platform run id as the agent's input
    assert run["node_states"]["why"]["status"] == "done"
    hb = client.get(f"/heartbeats/{run['node_states']['why']['heartbeat_id']}").json()
    assert '"run_id": "p-1"' in hb["input"]
    # the engine recorded the run as its own
    assert client.portal.call(client.app.state.store.is_platform_run, "p-1") is True
    assert client.portal.call(client.app.state.store.is_platform_run, "someone-elses") is False


def test_a_green_load_run_takes_the_true_branch(client):
    wf = _gated_run(
        kind="load_run",
        request={
            "scenario_ids": ["scn-1"],
            "environment_name": "${inputs.env}",
            "type": "steady",
            "target_tps": 500,
            "duration_s": 30,
        },
        extra_nodes=[
            {"id": "ok", "type": "condition", "expr": "${regress.passed} == true"},
            {"id": "look", "type": "tool", "tool": "list_connections", "args": {}},
        ],
        extra_edges=[
            {"from": "regress", "to": "ok"},
            {"from": "ok", "to": "look", "when": "true"},
            {"from": "ok", "to": "end", "when": "false"},
        ],
    )
    _publish(client, "workflow", "soak", wf)
    # a live load run answers with the coordinator's flat snapshot
    done = {
        "status": "completed",
        "sent": 15000,
        "received": 14990,
        "errors": 10,
        "tps": 0.0,
        "target_tps": 500.0,
        "elapsed_s": 30.0,
        "latency_ms": {"min": 2.0, "mean": 9.1, "p50": 8.0, "p95": 41.0, "p99": 77.5, "max": 120.0},
        "error_categories": {"timeout": 10},
    }
    be = PlatformBackend(script=[{"status": "running", "sent": 100}, done])
    _wire(client, be)
    run_id = client.post("/workflows/soak/run", json={"inputs": {"env": "perf"}}).json()["id"]
    _approve(client, run_id)
    run = _wait_run(client, run_id)
    assert run["status"] == "done", run
    # 500 tps is above the heartbeat cap (100): below a gate the engine runs it
    assert be.started[0][0] == "load_run" and be.started[0][1]["target_tps"] == 500
    assert run["results"]["regress"]["passed"] is True
    # "passed" is "ran to its end"; the numbers are there for a condition to judge
    summary = run["results"]["regress"]["summary"]
    assert (summary["p95_ms"], summary["errors"], summary["sent"]) == (41.0, 10, 15000)
    assert "error_categories" not in summary and "latency_ms" not in summary
    # a live load run's answer names no environment: the approved request does
    assert run["results"]["regress"]["environment"] == "perf"
    assert run["node_states"]["look"]["status"] == "done"


# -- what the human approved is what runs -----------------------------------------------


def test_each_gate_shows_only_the_runs_it_releases(client):
    """gate → first → again → second: the first gate's inbox does not claim
    the second run (it sits below its own gate), and the second request can
    use the first run's verdict because it is frozen at the second gate."""
    wf = {
        "inputs": {"env": "environment name"},
        "nodes": [
            {"id": "gate", "type": "approval", "roles": ["admin"]},
            {
                "id": "first",
                "type": "run",
                "kind": "scenario_run",
                "request": {"scenario_ids": ["scn-1"], "environment_name": "${inputs.env}"},
            },
            {"id": "again", "type": "approval", "roles": ["admin"]},
            {
                "id": "second",
                "type": "run",
                "kind": "scenario_run",
                "request": {
                    "scenario_ids": ["scn-1"],
                    "environment_name": "${inputs.env}",
                    "label": "after ${first.run_id}",
                },
            },
        ],
        "edges": [
            {"from": "gate", "to": "first"},
            {"from": "first", "to": "again"},
            {"from": "again", "to": "second"},
        ],
    }
    _publish(client, "workflow", "twice", wf)
    be = PlatformBackend(script=[{"status": "passed"}])
    _wire(client, be)
    run_id = client.post("/workflows/twice/run", json={"inputs": {"env": "uat"}}).json()["id"]
    first_gate = _approve(client, run_id)
    assert [r["node"] for r in first_gate["context"]["runs"]] == ["first"]
    _wait_node(client, run_id, "again", "waiting")
    pending = client.get(f"/approvals?run={run_id}").json()
    assert [a["node_id"] for a in pending] == ["again"]
    assert pending[0]["context"]["runs"] == [
        {
            "node": "second",
            "kind": "scenario_run",
            "request": {
                "scenario_ids": ["scn-1"],
                "environment_name": "uat",
                "label": "after p-1",
            },
        }
    ]
    r = client.post(f"/approvals/{pending[0]['id']}/decide", json={"decision": "approved"})
    assert r.status_code == 200, r.text
    run = _wait_run(client, run_id)
    assert run["status"] == "done", run
    assert [spec.get("label") for _, spec in be.started] == [None, "after p-1"]
    assert run["node_states"]["second"]["approved_gate"] == "again"


def test_the_request_is_frozen_at_the_gate_from_upstream_results(client):
    _publish(client, "agent", "picker", agent_spec(role="Picker"))
    wf = {
        "inputs": {},
        "nodes": [
            {"id": "pick", "type": "agent_task", "agent": "picker", "input": {}},
            {"id": "gate", "type": "approval", "roles": ["admin"]},
            {
                "id": "regress",
                "type": "run",
                "kind": "scenario_run",
                "request": {"set_id": "${pick.json.set}", "environment_name": "${pick.json.env}"},
            },
        ],
        "edges": [{"from": "pick", "to": "gate"}, {"from": "gate", "to": "regress"}],
    }
    _publish(client, "workflow", "picked", wf)
    be = PlatformBackend()
    _wire(
        client,
        be,
        {"Picker": lambda: FakeLLMBackend(final='{"set": "smoke", "env": "uat"}')},
    )
    run_id = client.post("/workflows/picked/run", json={"inputs": {}}).json()["id"]
    _wait_run(client, run_id, until=("waiting",))
    ap = client.get(f"/approvals?run={run_id}").json()[0]
    shown = ap["context"]["runs"][0]["request"]
    assert shown == {"set_id": "smoke", "environment_name": "uat"}
    # a result that changes after the gate was requested does not change the request
    store = client.app.state.store
    row = client.portal.call(store.get_run, run_id)
    row["results"]["pick"]["json"] = {"set": "everything", "env": "prod"}
    client.portal.call(
        lambda: store.save_run(
            run_id, status=row["status"], node_states=row["node_states"], results=row["results"]
        )
    )
    _approve(client, run_id)
    run = _wait_run(client, run_id)
    assert run["status"] == "done", run
    assert be.started == [("scenario_run", shown)]


def test_a_reference_produced_after_the_gate_fails_the_node(client):
    _publish(client, "agent", "late", agent_spec(role="Late"))
    wf = {
        "inputs": {},
        "nodes": [
            {"id": "gate", "type": "approval", "roles": ["admin"]},
            {"id": "late", "type": "agent_task", "agent": "late", "input": {}},
            {
                "id": "regress",
                "type": "run",
                "kind": "scenario_run",
                "request": {"scenario_ids": ["scn-1"], "environment_name": "${late.json.env}"},
            },
        ],
        "edges": [{"from": "gate", "to": "late"}, {"from": "late", "to": "regress"}],
    }
    _publish(client, "workflow", "late-ref", wf)  # `late` is upstream, so it publishes
    be = PlatformBackend()
    _wire(client, be, {"Late": lambda: FakeLLMBackend(final='{"env": "prod"}')})
    run_id = client.post("/workflows/late-ref/run", json={"inputs": {}}).json()["id"]
    ap = _approve(client, run_id)
    assert "had not finished" in ap["context"]["runs"][0]["error"]  # the human was told
    run = _wait_run(client, run_id)
    assert run["status"] == "failed"
    assert (
        "had not finished when gate 'gate' was requested" in run["node_states"]["regress"]["error"]
    )
    assert be.started == []


def test_a_rejected_gate_starts_nothing(client):
    _publish(client, "workflow", "no", _gated_run())
    be = PlatformBackend()
    _wire(client, be)
    run_id = client.post("/workflows/no/run", json={"inputs": {"env": "uat"}}).json()["id"]
    ap = client.get(f"/approvals?run={run_id}").json()[0]
    client.post(f"/approvals/{ap['id']}/decide", json={"decision": "rejected"})
    run = _wait_run(client, run_id)
    assert run["status"] == "rejected" and be.started == []


# -- publish-time rules (pure) ----------------------------------------------------------


def test_run_node_needs_a_gate_on_every_path_and_has_no_mock_exemption():
    bare = {
        "nodes": [
            {
                "id": "regress",
                "type": "run",
                "kind": "scenario_run",
                "request": {"scenario_ids": ["s"], "environment_name": "mock"},
            }
        ],
        "edges": [{"from": "regress", "to": "end"}],
    }
    assert any("needs an approval node on every path" in p for p in _problems(bare))
    # a gate a condition can skip gates nothing
    skippable = _gated_run(
        extra_nodes=[{"id": "c", "type": "condition", "expr": "1 == 1"}],
        extra_edges=[
            {"from": "c", "to": "gate", "when": "true"},
            {"from": "c", "to": "regress", "when": "false"},
        ],
    )
    assert any("regress" in p and "every path" in p for p in _problems(skippable))
    assert _problems(_gated_run()) == []


def test_inline_documents_and_unknown_keys_are_refused():
    def req(request, kind="scenario_run"):
        return _problems(_gated_run(kind=kind, request=request))

    assert any(
        "not allowed" in p and "scenarios" in p
        for p in req({"scenarios": [{"name": "inline"}], "environment_name": "uat"})
    )
    assert any(
        "not allowed" in p and "environment" in p
        for p in req(
            {"scenario_ids": ["s"], "environment": {"adapters": {}}, "environment_name": "uat"}
        )
    )
    assert any(
        "not allowed" in p and "debug" in p
        for p in req({"scenario_ids": ["s"], "environment_name": "uat", "debug": True})
    )
    assert any("environment_name" in p for p in req({"scenario_ids": ["s"]}))
    assert any("one of" in p for p in req({"environment_name": "uat"}))
    assert any(
        "not allowed" in p
        for p in req({"project_id": "p", "environment_name": "uat"}, kind="load_run")
    )
    # rendered values: an empty environment or an empty selection is refused
    assert runs.value_problems("scenario_run", {"scenario_ids": [], "environment_name": "uat"})
    assert runs.value_problems("scenario_run", {"scenario_ids": ["s"], "environment_name": ""})
    assert runs.value_problems(
        "load_run", {"mix": [{"scenario": {"inline": 1}}], "environment_name": "uat"}
    )
    assert runs.value_problems("scenario_run", {"set_id": "smoke", "environment_name": "uat"}) == []


def test_a_run_node_may_select_by_service_and_still_needs_its_gate():
    """ADR-0022 Decision 14: ``service`` is one more way to name what runs.
    It changes nothing about invariant 10: no gate, no publish."""
    by_service = {"service": "card-switch", "environment_name": "uat"}
    assert _problems(_gated_run(request=by_service)) == []
    bare = {
        "nodes": [
            {"id": "regress", "type": "run", "kind": "scenario_run", "request": by_service}
        ],
        "edges": [],
    }
    assert any("regress" in p and "approval" in p for p in _problems(bare))
    # beside another selector the orchestrator would answer 400 after the
    # approval: the same refusal at publish time
    for other in ({"scenario_ids": ["s"]}, {"project_id": "p"}, {"set_id": "smoke"}):
        problems = _problems(_gated_run(request={**by_service, **other}))
        assert any("'service'" in p and next(iter(other)) in p for p in problems), problems
    # a load run drives one transaction: it takes no service
    assert any(
        "not allowed" in p and "service" in p
        for p in _problems(_gated_run(kind="load_run", request=by_service))
    )
    # rendered values
    assert runs.value_problems("scenario_run", by_service) == []
    assert runs.value_problems("scenario_run", {"service": "", "environment_name": "uat"})
    assert runs.value_problems("scenario_run", {"service": ["a"], "environment_name": "uat"})


def test_a_run_node_may_widen_a_service_to_its_dependents():
    """ADR-0022 Decision 47: ``with_dependents`` is a flag beside ``service``,
    not a selector. The orchestrator answers 400 for it without ``service``:
    the same refusal at publish time."""
    wide = {"service": "card-switch", "with_dependents": True, "environment_name": "uat"}
    assert _problems(_gated_run(request=wide)) == []
    assert runs.value_problems("scenario_run", wide) == []
    for other in ({"scenario_ids": ["s"]}, {"project_id": "p"}):
        bad = {"with_dependents": True, "environment_name": "uat", **other}
        assert any("with_dependents" in p and "service" in p
                   for p in _problems(_gated_run(request=bad))), other
    # still a selector of its own
    assert any("'service'" in p for p in _problems(
        _gated_run(request={**wide, "set_id": "smoke"})))
    # a rendered value is a boolean, not a word
    for value in ("true", 1, ["x"]):
        assert runs.value_problems("scenario_run", {**wide, "with_dependents": value}) == [
            "with_dependents must be true or false"], value
    assert runs.value_problems("scenario_run", {**wide, "with_dependents": False}) == []
    # a load run takes no service, so it takes no dependents
    assert any("not allowed" in p and "with_dependents" in p
               for p in _problems(_gated_run(kind="load_run", request=wide)))


def test_a_service_is_frozen_at_the_gate_as_a_name_and_sent_as_it_was_shown(client):
    wf = _gated_run(request={"service": "${inputs.service}", "environment_name": "${inputs.env}"})
    wf["inputs"] = {"env": "environment name", "service": "service name"}
    _publish(client, "workflow", "by-service", wf)
    be = PlatformBackend()
    _wire(client, be, {})
    run_id = client.post(
        "/workflows/by-service/run", json={"inputs": {"env": "uat", "service": "card-switch"}}
    ).json()["id"]
    _wait_run(client, run_id, until=("waiting",))
    assert be.started == []  # nothing starts above the gate
    shown = client.get(f"/approvals?run={run_id}").json()[0]["context"]["runs"][0]["request"]
    assert shown == {"service": "card-switch", "environment_name": "uat"}
    _approve(client, run_id)
    assert _wait_run(client, run_id)["status"] == "done"
    # the name is what travels: the orchestrator resolves it when the run starts
    assert be.started == [("scenario_run", shown)]


def test_request_may_reference_only_inputs_and_upstream_nodes():
    wf = _gated_run(
        request={"scenario_ids": ["s"], "environment_name": "${other.json.env}"},
        extra_nodes=[{"id": "other", "type": "condition", "expr": "1 == 1"}],
        extra_edges=[{"from": "regress", "to": "other"}],
    )
    assert any("references 'other'" in p for p in _problems(wf))


def test_run_fields_are_refused_on_other_nodes_and_a_run_takes_no_label():
    for bad in (
        {"id": "t", "type": "tool", "tool": "list_runs", "kind": "scenario_run"},
        {"id": "r", "type": "run", "request": {}},
        {"id": "r", "type": "run", "kind": "network_start", "request": {}},
        {"id": "r", "type": "run", "kind": "scenario_run", "environment": "mock"},
    ):
        try:
            WorkflowSpec.model_validate({"nodes": [bad], "edges": []})
        except ValidationError:
            continue
        raise AssertionError(f"accepted {bad}")


# -- failures, and stopping what the engine started ---------------------------------------


def test_a_refused_start_fails_the_node_with_the_platform_error(client):
    _publish(client, "workflow", "dep", _gated_run())
    be = PlatformBackend(start_error="HTTP 424 /runs: required network 'n1' is not running")
    _wire(client, be)
    run_id = client.post("/workflows/dep/run", json={"inputs": {"env": "uat"}}).json()["id"]
    _approve(client, run_id)
    run = _wait_run(client, run_id)
    assert run["status"] == "failed"
    assert "HTTP 424" in run["node_states"]["regress"]["error"]
    assert be.stopped == []  # nothing was started, so nothing is stopped


def test_a_vanished_platform_run_fails_the_node(client):
    _publish(client, "workflow", "gone", _gated_run())
    be = PlatformBackend(script=[{"status": "running"}, None])
    _wire(client, be)
    run_id = client.post("/workflows/gone/run", json={"inputs": {"env": "uat"}}).json()["id"]
    _approve(client, run_id)
    run = _wait_run(client, run_id)
    assert run["status"] == "failed" and "404" in run["node_states"]["regress"]["error"]


def test_timeout_fails_the_node_and_cancels_its_platform_run(client, monkeypatch):
    monkeypatch.setattr(runs, "DEFAULT_TIMEOUT_S", 0.15)
    _publish(client, "workflow", "slow", _gated_run())
    be = PlatformBackend(script=[{"status": "running"}])
    _wire(client, be)
    run_id = client.post("/workflows/slow/run", json={"inputs": {"env": "uat"}}).json()["id"]
    _approve(client, run_id)
    run = _wait_run(client, run_id)
    assert run["status"] == "failed"
    st = run["node_states"]["regress"]
    assert "timed out" in st["error"] and st["platform_run_stopped"] is True
    assert be.stopped == [("scenario_run", "p-1")]


def test_cancelling_the_workflow_stops_only_its_own_platform_run(client):
    _publish(client, "workflow", "long", _gated_run(kind="load_run"))
    be = PlatformBackend(script=[{"status": "running"}])
    _wire(client, be)
    run_id = client.post("/workflows/long/run", json={"inputs": {"env": "perf"}}).json()["id"]
    _approve(client, run_id)
    _wait_node(client, run_id, "regress", "running")
    assert client.post(f"/runs/{run_id}/cancel").status_code == 200
    run = _wait_run(client, run_id)
    assert run["status"] == "cancelled"
    assert be.stopped == [("load_run", "p-1")]  # its own run, and no other


def test_pause_stops_run_nodes_too(client):
    _publish(client, "workflow", "held", _gated_run())
    be = PlatformBackend()
    _wire(client, be)
    run_id = client.post("/workflows/held/run", json={"inputs": {"env": "uat"}}).json()["id"]
    assert client.put("/pause", json={"paused": True}).status_code == 200
    _approve(client, run_id)
    run = _wait_run(client, run_id)
    assert run["status"] == "failed" and "paused" in run["node_states"]["regress"]["error"]
    assert be.started == []


# -- restart ------------------------------------------------------------------------------


def _fresh_engine(client):
    old = client.app.state.engine
    old.stop()
    fresh = Engine(
        client.app.state.store,
        client.app.state.alerts,
        launch_heartbeat=old.launch_heartbeat,
        tool_backend=old.tool_backend,
        retry_s=0.02,
    )
    client.app.state.engine = fresh
    return fresh


def test_restart_reattaches_to_the_platform_run_and_starts_nothing_twice(client):
    _publish(client, "workflow", "resume", _gated_run())
    be = PlatformBackend(script=[{"status": "running"}])
    _wire(client, be)
    run_id = client.post("/workflows/resume/run", json={"inputs": {"env": "uat"}}).json()["id"]
    _approve(client, run_id)
    _wait_node(client, run_id, "regress", "running")

    fresh = _fresh_engine(client)  # the old engine and its watcher are gone
    be.script = [{"status": "passed", "summary": {"status": "passed", "total": 1}}]
    assert client.portal.call(fresh.reconcile) == [run_id]
    run = _wait_run(client, run_id)
    assert run["status"] == "done" and run["results"]["regress"]["passed"] is True
    assert len(be.started) == 1


def test_a_start_with_unknown_outcome_is_failed_not_replayed(client):
    _publish(client, "workflow", "unknown", _gated_run())
    be = PlatformBackend(script=[{"status": "running"}])
    _wire(client, be)
    run_id = client.post("/workflows/unknown/run", json={"inputs": {"env": "uat"}}).json()["id"]
    _approve(client, run_id)
    _wait_node(client, run_id, "regress", "running")
    # the row as a crash between "saved as starting" and "POST answered" leaves it
    client.app.state.engine.stop()
    store = client.app.state.store
    row = client.portal.call(store.get_run, run_id)
    st = row["node_states"]["regress"]
    st["status"] = "starting"
    st.pop("platform_run")
    client.portal.call(
        lambda: store.save_run(
            run_id, status="running", node_states=row["node_states"], results=row["results"]
        )
    )
    fresh = _fresh_engine(client)
    client.portal.call(fresh.reconcile)
    run = _wait_run(client, run_id)
    assert run["status"] == "failed"
    assert "not replayed" in run["node_states"]["regress"]["error"]
    assert len(be.started) == 1  # the one before the "crash"; reconcile added none


# -- the REST operations the engine calls (the fake above stands in for these) ----------


def test_the_rest_backend_calls_the_orchestrators_run_endpoints():
    """Every test above drives a fake platform. This pins what the real
    backend sends: method, URL (ids percent-encoded) and body, and that a 404
    on a poll is ``None`` (the engine reads that as "the run is gone")."""
    seen: list[tuple] = []

    def fake_request(method, url, body=None, **kw):
        seen.append((method, url, body))
        if "/missing" in url:
            raise RuntimeError(f"HTTP 404 {url}: run not found")
        return {"run_id": "p-1", "status": "pending"}

    be = RestBackend(fake_request, "http://s", "http://r", "http://i")
    spec = {"scenario_ids": ["scn-1"], "environment_name": "uat"}
    assert be.start_run(spec)["run_id"] == "p-1"
    assert be.start_load_run(spec)["run_id"] == "p-1"
    be.get_run("a b")
    be.get_load_run("a/b")
    be.cancel_run("a b")
    be.stop_load_run("a/b")
    assert seen == [
        ("POST", "http://r/runs", spec),
        ("POST", "http://r/load-runs", spec),
        ("GET", "http://r/runs/a%20b", None),
        ("GET", "http://r/load-runs/a%2Fb", None),
        ("POST", "http://r/runs/a%20b/cancel", {}),
        ("POST", "http://r/load-runs/a%2Fb/stop", {}),
    ]
    assert be.get_run("missing") is None and be.get_load_run("missing") is None

    # any other failure of a poll is raised: the watcher waits it out
    def down(method, url, body=None, **kw):
        raise RuntimeError(f"HTTP 0 {url}: connection error")

    with pytest.raises(RuntimeError):
        RestBackend(down, "http://s", "http://r").get_run("p-1")
