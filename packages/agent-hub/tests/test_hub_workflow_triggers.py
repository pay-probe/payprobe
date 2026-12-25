"""Workflow triggers (ADR-0020): a schedule or a platform event starts a run
of a workflow with no human present, and that run can do nothing but read
until a human approves a gate in it.

Each test names one promise: an event starts a run with inputs mapped from
the event; a schedule starts one when due and not twice; the four fences
(paused, duplicate, max_active, own_run) hold; a triggered run acts as the
human who approved its gate, never as itself; publishing refuses a trigger
that leaves an input unset.
"""

import time
from datetime import UTC, datetime, timedelta

from agent_hub.llm import FakeLLMBackend
from agent_hub.models import WorkflowSpec
from agent_hub.validate import validate_workflow_spec
from hub_testkit import agent_spec
from pydantic import ValidationError
from test_hub_run_nodes import PlatformBackend, _publish, _wait_run, _wire

# -- helpers -----------------------------------------------------------------------------


def _triage_workflow(triggers, with_rerun=True):
    """triage (reads) -> gate -> rerun (a run node). The shape of ADR-0020's
    nightly regression follow-up: unattended up to the gate, human after."""
    nodes = [
        {
            "id": "why",
            "type": "agent_task",
            "agent": "triage",
            "input": {"run_id": "${inputs.run_id}"},
        },
        {"id": "gate", "type": "approval", "roles": ["admin", "operator"]},
    ]
    edges = [{"from": "why", "to": "gate"}]
    if with_rerun:
        nodes.append(
            {
                "id": "rerun",
                "type": "run",
                "kind": "scenario_run",
                "request": {
                    "scenario_ids": "${inputs.scenario_ids}",
                    "environment_name": "${inputs.env}",
                },
            }
        )
        edges.append({"from": "gate", "to": "rerun"})
    return {
        "inputs": {"run_id": "failed run", "scenario_ids": "ids", "env": "environment"},
        "nodes": nodes,
        "edges": edges,
        "triggers": triggers,
    }


_ON_FAILED = {
    "kind": "event",
    "event": "run.failed",
    "inputs": {
        "run_id": "${event.run_id}",
        "scenario_ids": "${event.scenario_ids}",
        "env": "${event.environment}",
    },
}


def _event(client, run_id="r-9", event="run.failed", **subject):
    body = {
        "event": event,
        "subject": {"run_id": run_id, "environment": "uat", "scenario_ids": ["scn-1"], **subject},
    }
    r = client.post("/events", json=body)
    assert r.status_code == 202, r.text
    return r.json()


def _setup(client, triggers, backend=None, **kw):
    _publish(client, "agent", "triage", agent_spec(role="Triage"))
    _publish(client, "workflow", "followup", _triage_workflow(triggers, **kw))
    be = backend or PlatformBackend()
    _wire(client, be, {"Triage": lambda: FakeLLMBackend(final='{"category": "timeout"}')})
    return be


def _problems(spec: dict):
    return validate_workflow_spec(WorkflowSpec.model_validate(spec), {}.get)


# -- events --------------------------------------------------------------------------------


def test_an_event_starts_a_run_with_inputs_mapped_from_the_event(client):
    be = _setup(client, [_ON_FAILED])
    out = _event(client)
    assert [w["status"] for w in out["workflows"]] == ["running"]
    run_id = out["workflows"][0]["run_id"]
    run = _wait_run(client, run_id, until=("waiting",))
    assert run["inputs"] == {"run_id": "r-9", "scenario_ids": ["scn-1"], "env": "uat"}
    assert run["invoked_by"] == "event:run.failed"
    assert run["principal"] == {
        "sub": "event:run.failed",
        "roles": [],
        "trigger": "event:run.failed",
    }
    # unattended up to the gate: the agent read, nothing was started
    assert run["node_states"]["why"]["status"] == "done"
    assert be.started == []
    # the inbox shows what approving would run, built from the event
    ap = client.get(f"/approvals?run={run_id}").json()[0]
    assert ap["context"]["runs"][0]["request"] == {
        "scenario_ids": ["scn-1"],
        "environment_name": "uat",
    }
    assert client.get("/health").json()["wakes"]["workflows_started"] == 1


def test_an_event_nobody_listens_to_starts_nothing(client):
    _setup(client, [_ON_FAILED])
    assert _event(client, event="run.completed")["workflows"] == []
    assert client.get("/runs").json() == []


def test_the_same_event_twice_is_one_run_and_a_different_run_is_a_second(client):
    _setup(client, [_ON_FAILED])
    first = _event(client, run_id="r-1")["workflows"][0]
    again = _event(client, run_id="r-1")["workflows"][0]
    other = _event(client, run_id="r-2")["workflows"][0]
    assert first["status"] == "running"
    assert (again["status"], again["skipped"]) == ("skipped", "duplicate")
    assert other["status"] == "running" and other["run_id"] != first["run_id"]
    assert client.get("/health").json()["wakes"]["workflows_skipped"] == {"duplicate": 1}


def test_max_active_caps_the_runs_parked_at_a_gate(client):
    _setup(client, [{**_ON_FAILED, "max_active": 2}])
    statuses = [_event(client, run_id=f"r-{i}")["workflows"][0] for i in range(4)]
    assert [s["status"] for s in statuses] == ["running", "running", "skipped", "skipped"]
    assert statuses[2]["skipped"] == "max_active"
    # deciding one frees a slot
    first = _wait_run(client, statuses[0]["run_id"], until=("waiting",))
    ap = client.get(f"/approvals?run={first['id']}").json()[0]
    client.post(f"/approvals/{ap['id']}/decide", json={"decision": "rejected"})
    assert _event(client, run_id="r-9")["workflows"][0]["status"] == "running"


def test_nothing_is_triggered_while_paused(client):
    _setup(client, [_ON_FAILED])
    client.put("/pause", json={"paused": True})
    out = _event(client)["workflows"]
    assert [(w["status"], w["skipped"]) for w in out] == [("skipped", "paused")]
    assert client.get("/runs").json() == []


def test_an_event_about_a_run_the_engine_started_triggers_no_workflow(client):
    """The loop guard: rerun fails -> run.failed -> the same workflow again ->
    another rerun. The engine knows its own platform runs and stops there."""
    be = _setup(client, [_ON_FAILED], backend=PlatformBackend(script=[{"status": "failed"}]))
    run_id = _event(client, run_id="nightly-1")["workflows"][0]["run_id"]
    _wait_run(client, run_id, until=("waiting",))
    ap = client.get(f"/approvals?run={run_id}").json()[0]
    assert (
        client.post(f"/approvals/{ap['id']}/decide", json={"decision": "approved"}).status_code
        == 200
    )
    run = _wait_run(client, run_id)
    assert run["status"] == "done" and run["results"]["rerun"]["passed"] is False
    assert be.started[0][1] == {"scenario_ids": ["scn-1"], "environment_name": "uat"}
    # the orchestrator now reports the rerun (p-1) as failed
    out = _event(client, run_id="p-1")["workflows"]
    assert [(w["status"], w["skipped"]) for w in out] == [("skipped", "own_run")]
    assert len(client.get("/runs").json()) == 1


# -- schedules -----------------------------------------------------------------------------


def test_a_schedule_starts_a_run_when_due_and_not_twice(client):
    _setup(
        client,
        [
            {
                "kind": "schedule",
                "interval_sec": 3600,
                "inputs": {"run_id": "latest", "scenario_ids": ["scn-1"], "env": "uat"},
            }
        ],
    )
    wakes = client.app.state.wakes
    now = datetime.now(UTC)
    first = client.portal.call(wakes.tick_workflow_schedules, now)
    assert [w["status"] for w in first] == ["running"] and first[0]["trigger"] == "schedule:0"
    run = _wait_run(client, first[0]["run_id"], until=("waiting",))
    assert run["invoked_by"] == "scheduler" and run["principal"]["trigger"] == "schedule:0"
    # the next tick is not due; an hour later it is due but the first run is
    # still parked at its gate with the same inputs
    assert client.portal.call(wakes.tick_workflow_schedules, now + timedelta(seconds=30)) == []
    later = client.portal.call(wakes.tick_workflow_schedules, now + timedelta(hours=1, seconds=1))
    assert [(w["status"], w["skipped"]) for w in later] == [("skipped", "duplicate")]
    assert len(client.get("/runs").json()) == 1


def test_no_schedule_fires_while_paused(client):
    _setup(
        client,
        [
            {
                "kind": "schedule",
                "daily_at": "00:00",
                "inputs": {"run_id": "x", "scenario_ids": ["s"], "env": "uat"},
            }
        ],
    )
    client.put("/pause", json={"paused": True})
    assert client.portal.call(client.app.state.wakes.tick_workflow_schedules) == []


# -- authority -----------------------------------------------------------------------------


def test_a_triggered_run_acts_as_the_human_who_approved_its_gate(client, monkeypatch):
    """With real tokens: before the gate the run's calls carry the role-less
    event principal; the rerun below the gate carries the approver's subject
    and roles, and an ``act`` claim naming the workflow run."""
    import jwt

    be = _setup(client, [_ON_FAILED])
    tokens: list[dict] = []

    def factory(token):
        tokens.append(jwt.decode(token, "k" * 32, algorithms=["HS256"]))
        return be

    client.app.state.backend_factory = factory
    monkeypatch.setenv("PAYPROBE_ENV", "production")
    monkeypatch.setenv("AUTH_JWT_SECRET", "k" * 32)
    now = int(time.time())

    def bearer(**claims):
        return {
            "Authorization": "Bearer " + jwt.encode({**claims, "exp": now + 300}, "k" * 32, "HS256")
        }

    svc = bearer(sub="orchestrator", svc="orchestrator")
    r = client.post(
        "/events",
        json={
            "event": "run.failed",
            "subject": {"run_id": "r-1", "environment": "uat", "scenario_ids": ["scn-1"]},
        },
        headers=svc,
    )
    assert r.status_code == 202, r.text
    run_id = r.json()["workflows"][0]["run_id"]
    ann = bearer(sub="ann", roles=["operator"])
    t0 = time.time()
    while time.time() - t0 < 8:
        run = client.get(f"/runs/{run_id}", headers=ann).json()
        if run["status"] == "waiting":
            break
        time.sleep(0.02)
    assert run["status"] == "waiting", run
    # the unattended part ran as the event, with no roles
    assert tokens and all(t["sub"] == "event:run.failed" and t["roles"] == [] for t in tokens)
    tokens.clear()

    # a service credential cannot decide the gate; a human with the role can
    ap = client.get(f"/approvals?run={run_id}", headers=ann).json()[0]
    assert (
        client.post(
            f"/approvals/{ap['id']}/decide", json={"decision": "approved"}, headers=svc
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/approvals/{ap['id']}/decide", json={"decision": "approved"}, headers=ann
        ).status_code
        == 200
    )
    t0 = time.time()
    while time.time() - t0 < 8:
        run = client.get(f"/runs/{run_id}", headers=ann).json()
        if run["status"] in ("done", "failed"):
            break
        time.sleep(0.02)
    assert run["status"] == "done", run
    assert run["results"]["gate"]["by"] == "ann" and run["results"]["gate"]["roles"] == ["operator"]
    assert run["node_states"]["rerun"]["acting"] == {"sub": "ann", "roles": ["operator"]}
    assert tokens and all(t["sub"] == "ann" and t["roles"] == ["operator"] for t in tokens)
    assert all(
        t["act"]["agent"] == "workflow:followup" and t["act"]["heartbeat"] == run_id for t in tokens
    )
    assert all("svc" not in t for t in tokens)


# -- publish-time rules (pure) -------------------------------------------------------------


def test_a_trigger_must_supply_every_input_and_only_from_the_event():
    missing = _triage_workflow(
        [{"kind": "event", "event": "run.failed", "inputs": {"run_id": "${event.run_id}"}}]
    )
    assert any("no value for workflow input 'env'" in p for p in _problems(missing))
    extra = _triage_workflow([{**_ON_FAILED, "inputs": {**_ON_FAILED["inputs"], "nope": 1}}])
    assert any("'nope' is not a declared workflow input" in p for p in _problems(extra))
    peeking = _triage_workflow(
        [{**_ON_FAILED, "inputs": {**_ON_FAILED["inputs"], "env": "${why.result}"}}]
    )
    assert any("only ${event.*}" in p for p in _problems(peeking))
    templ = _triage_workflow(
        [
            {
                "kind": "schedule",
                "interval_sec": 60,
                "inputs": {"run_id": "${event.x}", "scenario_ids": [], "env": "uat"},
            }
        ]
    )
    assert any("literal inputs" in p for p in _problems(templ))


def test_trigger_shapes_are_checked():
    for bad in (
        {"kind": "schedule", "inputs": {}},
        {"kind": "event", "inputs": {}},
        {"kind": "event", "event": "run.failed", "interval_sec": 60},
        {"kind": "schedule", "daily_at": "25:00"},
        {"kind": "manual"},
        {"kind": "event", "event": "run.failed", "max_active": 0},
    ):
        try:
            WorkflowSpec.model_validate(_triage_workflow([bad]))
        except ValidationError:
            continue
        raise AssertionError(f"accepted {bad}")


def test_a_triggered_workflow_still_needs_its_run_node_gated():
    wf = _triage_workflow([_ON_FAILED])
    wf["edges"] = [{"from": "why", "to": "rerun"}]  # the gate is bypassed
    assert any("rerun" in p and "every path" in p for p in _problems(wf))
