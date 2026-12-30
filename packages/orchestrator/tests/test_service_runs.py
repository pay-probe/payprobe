"""ADR-0022 phase 2: a run and the service registry.

Three subjects:

* the stamp: what a built run covers, read from the wired run (Decision 12);
* run by service: ``CreateRunRequest.service`` (Decision 14);
* the status board: one row per service and environment (Decision 15).

The registry is a fake ``_http_get_json``. The runs at the end go through the
real engine in mock mode.
"""
import copy
import os
import sqlite3

os.environ["DISABLE_SCHEDULER"] = "1"

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from orchestrator.api import main as m  # noqa: E402
from orchestrator.api.run_store import RunStore, service_verdicts  # noqa: E402

CONNECTIONS = [
    {"name": "sw_auth", "adapter": "tcp", "protocol": "iso8583", "host": "10.0.1.50",
     "port": 7001, "service": "switch", "default": True},
    {"name": "sw_backup", "adapter": "tcp", "protocol": "iso8583", "host": "10.0.1.51",
     "port": 7001, "service": "switch"},
    {"name": "iss_a", "adapter": "tcp", "protocol": "iso8583", "host": "10.0.3.1",
     "port": 7101, "service": "issuer-a"},
    {"name": "iss_b", "adapter": "tcp", "protocol": "iso8583", "host": "10.0.3.2",
     "port": 7102, "service": "issuer-b"},
    {"name": "fraud_http", "adapter": "http", "base_url": "http://fraud.test",
     "service": "fraud-api"},
    {"name": "plain", "adapter": "http", "base_url": "http://plain.test"},  # no service
]
GROUPS = [
    {"id": "grp-issuers", "name": "issuers",
     "members": [{"connection": "iss_a"}, {"connection": "iss_b"}]},
]


def _step(step_id, target="tcp_iso8583", connection=None, kind="action", expect="00", **config):
    cfg = dict(config)
    if connection:
        cfg["connection"] = connection
    step = {"id": step_id, "kind": kind, "target": target, "action": "send_0200",
            "payload": {"amount": 100, "pan": "4111111111111111"}, "config": cfg}
    if kind == "action":
        step["assertions"] = [{"field": "response_code", "operator": "eq", "expected": expect}]
    return step


SCENARIOS = {
    "sc-pick": {"id": "sc-pick", "name": "picks the backup",
                "steps": [_step("s1", connection="sw_backup")]},
    "sc-bare": {"id": "sc-bare", "name": "bare ISO step", "steps": [_step("s1")]},
    "sc-group": {"id": "sc-group", "name": "issuer group",
                 "steps": [_step("s1", connection="issuers")]},
    "sc-http": {"id": "sc-http", "name": "typed URL only",
                "steps": [_step("s1", kind="http", target="", url="http://fraud.test/score")]},
    "sc-plain": {"id": "sc-plain", "name": "a connection of no service",
                 "steps": [_step("s1", target="http", connection="plain")]},
    "sc-red": {"id": "sc-red", "name": "fails on the fraud API",
               "steps": [_step("s1", target="http", connection="fraud_http", expect="never")]},
    # a parent whose only way to the fraud API is a called sub-scenario
    "sc-parent": {"id": "sc-parent", "name": "calls a sub-scenario",
                  "steps": [_step("c1", kind="call", target="", scenario_id="sc-sub")]},
    "sc-sub": {"id": "sc-sub", "name": "sub-scenario",
               "steps": [_step("s1", target="http", connection="fraud_http")]},
}

#: what the registry's index answers for GET /services/{name}
SERVICE_SCENARIOS = {
    "switch": ["sc-pick", "sc-bare"],
    "fraud-api": ["sc-red"],
    "issuer-a": ["sc-group"],
    "idle": [],  # registered, covered by nothing
}


#: a stamp entry of a service that declared no build
NO_BUILD = {"build": None, "source": None, "set_by": None, "set_at": None}


def _http_error(url: str, status: int, body: dict) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", url)
    return httpx.HTTPStatusError(
        f"HTTP {status}", request=request, response=httpx.Response(status, json=body, request=request))


@pytest.fixture()
def registry(monkeypatch):
    """A scenario-service that holds the fixtures above. ``state['down']``
    makes every read fail like an unreachable host."""
    state = {"down": False, "services": copy.deepcopy(SERVICE_SCENARIOS), "route": True,
             # phase 5: {service: {environment: build}}, the impact view per
             # service, and whether the registry knows those two answers
             "builds": {}, "impact": {}, "impact_route": True, "list_down": False,
             "reads": []}
    conns = {c["name"]: c for c in CONNECTIONS}

    async def fake_get(url):
        if state["down"]:
            raise httpx.ConnectError("connection refused", request=httpx.Request("GET", url))
        path = url.split("://", 1)[-1].split("/", 1)[-1].split("?", 1)[0]
        parts = path.split("/")
        state["reads"].append(path)
        if path == "services":
            if state["list_down"]:
                raise httpx.ConnectError("connection refused", request=httpx.Request("GET", url))
            if not state["route"]:
                raise _http_error(url, 404, {"detail": "Not Found"})
            return {"services": [
                {"name": n, "builds": copy.deepcopy(state["builds"].get(n, {}))}
                for n in sorted(set(state["services"]) | set(state["builds"]))]}
        if parts[0] == "services" and len(parts) == 3 and parts[2] == "impact":
            if not (state["route"] and state["impact_route"]):
                raise _http_error(url, 404, {"detail": "Not Found"})
            if parts[1] not in state["services"]:
                raise _http_error(url, 404, {"detail": f"no service '{parts[1]}'"})
            return {"service": parts[1],
                    "scenarios": [{"id": i} for i in state["impact"].get(parts[1], [])]}
        if path == "connections":
            return copy.deepcopy(CONNECTIONS)
        if path == "participant-groups":
            return copy.deepcopy(GROUPS)
        if parts[0] == "connections" and len(parts) == 2 and parts[1] in conns:
            return copy.deepcopy(conns[parts[1]])
        if parts[0] == "scenarios" and len(parts) == 2:
            if parts[1] in SCENARIOS:
                return copy.deepcopy(SCENARIOS[parts[1]])
            raise _http_error(url, 404, {"detail": f"scenario {parts[1]} not found"})
        if parts[0] == "services" and len(parts) == 2:
            if not state["route"]:  # a scenario-service from before ADR-0022
                raise _http_error(url, 404, {"detail": "Not Found"})
            if parts[1] not in state["services"]:
                raise _http_error(url, 404, {"detail": f"no service '{parts[1]}'"})
            return {"name": parts[1],
                    "scenarios": [{"id": i, "via": "direct"} for i in state["services"][parts[1]]]}
        raise _http_error(url, 404, {"detail": "Not Found"})

    monkeypatch.setattr(m, "_http_get_json", fake_get)
    monkeypatch.setattr(m, "run_store", RunStore(":memory:"))
    return state


def _req(**over):
    over.setdefault("environment_name", "mock")
    return m.CreateRunRequest(**over)


# -- the stamp ---------------------------------------------------------------------


async def test_the_stamp_names_what_each_scenario_reaches(registry):
    _env, scs, _label, covers = await m._resolve_run_covered(
        _req(scenario_ids=["sc-pick", "sc-bare", "sc-group", "sc-http", "sc-plain"]))
    assert covers == {
        "sc-pick": ["switch"],                  # a picked connection
        "sc-bare": ["switch"],                  # the default of its type
        "sc-group": ["issuer-a", "issuer-b"],   # every member of the group
    }
    # an http node dials a typed URL, and "plain" names no service: neither is stamped
    assert m._service_stamp(covers) == {
        "issuer-a": {"scenario_ids": ["sc-group"], **NO_BUILD},
        "issuer-b": {"scenario_ids": ["sc-group"], **NO_BUILD},
        "switch": {"scenario_ids": ["sc-bare", "sc-pick"], **NO_BUILD},
    }


async def test_a_step_inside_a_called_sub_scenario_is_not_wired_so_it_is_not_stamped(registry):
    """ADR-0022 defect 3, the state with ``PAYPROBE_WIRE_SUB_SCENARIOS`` off
    (the default): the attach functions wire a scenario's own steps only. The
    sub-scenario picks ``fraud_http``; the run leaves its step on the catalog
    target and never places the connection. The stamp records what the run
    does, not what the editor shows."""
    env, scs, _label, covers = await m._resolve_run_covered(_req(scenario_ids=["sc-parent"]))
    sub_step = scs[0]["subflows"]["sc-sub"]["steps"][0]
    assert sub_step["target"] == "http"            # not re-pointed at fraud_http
    assert "fraud_http" not in env["adapters"]     # and the connection is not in the run
    assert covers == {}


async def test_with_sub_scenarios_wired_the_step_reaches_its_connection_and_is_stamped(
    registry, monkeypatch,
):
    """The same run with the setting on (item 23): the step is pointed at the
    connection it picked, the connection is in the run, the service is
    stamped. ``test_sub_scenario_wiring.py`` holds the rest."""
    monkeypatch.setattr(m, "_WIRE_SUB_SCENARIOS", True)
    env, scs, _label, covers = await m._resolve_run_covered(_req(scenario_ids=["sc-parent"]))
    sub_step = scs[0]["subflows"]["sc-sub"]["steps"][0]
    assert sub_step["target"] == "fraud_http"
    assert env["adapters"]["fraud_http"]["base_url"] == "http://fraud.test"
    assert covers == {"sc-parent": ["fraud-api"]}


async def test_a_sub_scenario_step_counts_when_the_run_does_place_its_target(registry, monkeypatch):
    """Same rule, other outcome: the sub-scenario's bare step names a target
    that a step of the parent placed. The call then does reach it."""
    scenarios = copy.deepcopy(SCENARIOS)
    scenarios["sc-sub"]["steps"] = [_step("s1", target="fraud_http")]
    scenarios["sc-parent"]["steps"].append(_step("p1", target="http", connection="plain"))
    scenarios["sc-other"] = {"id": "sc-other", "name": "places the fraud API",
                             "steps": [_step("s1", target="http", connection="fraud_http")]}
    real = m._http_get_json

    async def fake_get(url):
        name = url.rsplit("/", 1)[-1]
        if "/scenarios/" in url and name in scenarios:
            return copy.deepcopy(scenarios[name])
        return await real(url)

    monkeypatch.setattr(m, "_http_get_json", fake_get)
    _env, _scs, _label, covers = await m._resolve_run_covered(
        _req(scenario_ids=["sc-parent", "sc-other"]))
    assert covers == {"sc-parent": ["fraud-api"], "sc-other": ["fraud-api"]}


async def test_the_stamp_uses_the_ids_the_summary_reports_for_a_data_driven_run(registry):
    _env, _scs, _label, covers = await m._resolve_run_covered(
        _req(scenario_ids=["sc-pick"], dataset=[{"amount": 1}, {"amount": 2}]))
    assert covers == {"sc-pick#r1": ["switch"], "sc-pick#r2": ["switch"]}


async def test_with_the_legacy_precedence_an_inline_adapter_of_the_same_name_is_not_the_connection(
    registry, monkeypatch,
):
    monkeypatch.setattr(m, "_CONNECTION_OVERRIDE_WINS", False)
    env = {"name": "inline", "mode": "mock", "adapters": {"sw_backup": {"adapter": "tcp", "host": "x"}}}
    _env, _scs, _label, covers = await m._resolve_run_covered(
        m.CreateRunRequest(environment=env, scenario_ids=["sc-pick"]))
    assert covers == {}  # the step runs on the environment's own adapter


async def test_a_step_pinned_to_another_environment_still_reaches_its_connection(registry):
    scenarios = [copy.deepcopy(SCENARIOS["sc-pick"])]
    scenarios[0]["steps"][0]["environment_override"] = "uat"
    _env, scs, _label, covers = await m._resolve_run_covered(
        m.CreateRunRequest(environment_name="mock", scenarios=scenarios))
    assert covers == {"sc-pick": ["switch"]}


async def test_an_unreachable_registry_gives_an_empty_stamp_and_the_run_still_builds(registry):
    registry["down"] = True
    scenarios = [copy.deepcopy(SCENARIOS["sc-bare"])]
    env = {"name": "inline", "mode": "mock", "adapters": {}}
    _env, scs, _label, covers = await m._resolve_run_covered(
        m.CreateRunRequest(environment=env, scenarios=scenarios))
    assert covers == {} and len(scs) == 1


async def test_fixture_scenarios_are_not_in_the_stamp(registry):
    resp = await m.create_run(_req(scenario_ids=["sc-http"],
                                   fixtures={"before": ["sc-pick"]}))
    rec = m.RUNS[resp.run_id]
    await rec.task
    assert rec.fixtures and rec.services == {}
    assert m.run_store.get(resp.run_id)["services"] == {}


async def test_the_stamp_never_reaches_the_worker(registry):
    """It is stored on the run row. The environment and the scenario documents
    are what the worker receives, and they carry no service name."""
    import json

    env, scs, _label, covers = await m._resolve_run_covered(
        _req(scenario_ids=["sc-pick", "sc-group", "sc-red"]))
    assert sorted({n for names in covers.values() for n in names}) == [
        "fraud-api", "issuer-a", "issuer-b", "switch"]
    sent = json.dumps([env, scs])
    for name in ("fraud-api", "issuer-a", "issuer-b", '"switch"', '"service"'):
        assert name not in sent, name


# -- run by service ------------------------------------------------------------------


@pytest.mark.parametrize("other", [
    {"scenario_ids": ["sc-pick"]}, {"project_id": "p1"}, {"set_id": "smoke"},
    {"scenarios": [{"id": "x", "steps": []}]}, {"scenarios": []},
])
async def test_service_with_another_selector_is_a_400(registry, other):
    with pytest.raises(HTTPException) as exc:
        await m._resolve_run_covered(_req(service="switch", **other))
    assert exc.value.status_code == 400 and "'service'" in exc.value.detail
    assert next(iter(other)) in exc.value.detail


async def test_the_older_selectors_keep_their_silent_precedence(registry):
    """Only ``service`` is strict. A stored schedule that names ids and a
    project keeps running its ids."""
    _env, scs, _label, _covers = await m._resolve_run_covered(
        _req(scenario_ids=["sc-pick"], project_id="p1"))
    assert [s["id"] for s in scs] == ["sc-pick"]


async def test_a_run_by_service_runs_the_scenarios_the_index_names(registry):
    _env, scs, label, covers = await m._resolve_run_covered(_req(service="switch"))
    assert [s["id"] for s in scs] == ["sc-pick", "sc-bare"]
    assert label == "service: switch"
    assert covers == {"sc-pick": ["switch"], "sc-bare": ["switch"]}
    _env, _scs, label, _covers = await m._resolve_run_covered(_req(service="switch", label="nightly"))
    assert label == "nightly"


async def test_a_run_by_service_never_falls_back_to_another_selection(registry, monkeypatch):
    def no_defaults():
        raise AssertionError("a run by service must not load the bundled examples")

    for case, status, words in [
        ("ghost", 404, "no service 'ghost'"),
        ("idle", 400, "no scenario covers service 'idle'"),
    ]:
        monkeypatch.setattr(m, "_load_defaults", no_defaults)
        with pytest.raises(HTTPException) as exc:
            await m._resolve_run_covered(
                m.CreateRunRequest(environment={"mode": "mock"}, service=case))
        assert exc.value.status_code == status and words in exc.value.detail

    registry["route"] = False  # an older scenario-service: say so, do not call it "no service"
    with pytest.raises(HTTPException) as exc:
        await m._resolve_run_covered(m.CreateRunRequest(environment={"mode": "mock"}, service="switch"))
    assert exc.value.status_code == 502 and "service registry" in exc.value.detail

    registry["down"] = True
    with pytest.raises(HTTPException) as exc:
        await m._resolve_run_covered(m.CreateRunRequest(environment={"mode": "mock"}, service="switch"))
    assert exc.value.status_code == 502 and "unreachable" in exc.value.detail


async def test_a_service_name_is_sent_as_one_path_segment(registry, monkeypatch):
    seen = []
    real = m._http_get_json

    async def spy(url):
        seen.append(url)
        return await real(url)

    monkeypatch.setattr(m, "_http_get_json", spy)
    with pytest.raises(HTTPException):
        await m._service_scenario_ids("a/b?x=1")
    assert seen == [f"{m.SCENARIO_API_URL}/services/a%2Fb%3Fx%3D1"]


async def test_a_schedule_resolves_its_service_at_each_firing(registry):
    sched = {"kind": "run", "label": "nightly switch",
             "request": {"service": "switch", "environment_name": "mock"}}
    run_id = await m._trigger_schedule(sched)
    await m.RUNS[run_id].task
    assert sorted(m.run_store.get(run_id)["services"]) == ["switch"]
    # the nightly run is the one the board exists for: it files its row
    assert [(r["environment"], r["run_id"]) for r in m.run_store.service_status("switch")] == [
        ("mock", run_id)]

    registry["services"]["switch"] = ["sc-bare"]  # the coverage changed since it was stored
    run_id = await m._trigger_schedule(sched)
    await m.RUNS[run_id].task
    assert m.run_store.get(run_id)["services"]["switch"]["scenario_ids"] == ["sc-bare"]

    del registry["services"]["switch"]  # the service was deleted: the firing fails, loudly
    with pytest.raises(HTTPException) as exc:
        await m._trigger_schedule(sched)
    assert exc.value.status_code == 404 and "switch" in exc.value.detail


def test_a_schedule_with_service_and_another_selector_is_refused_when_saved(registry):
    with TestClient(m.app) as c:
        bad = c.post("/schedules", json={
            "label": "x", "interval_sec": 3600,
            "request": {"service": "switch", "set_id": "smoke", "environment_name": "mock"}})
        assert bad.status_code == 400 and "set_id" in bad.json()["detail"]
        ok = c.post("/schedules", json={
            "label": "x", "interval_sec": 3600,
            "request": {"service": "switch", "environment_name": "mock"}})
        assert ok.status_code == 201
        c.delete(f"/schedules/{ok.json()['id']}")


# -- the verdict ---------------------------------------------------------------------


def _summary(**statuses):
    return {"scenarios": [{"scenario_id": k.replace("_", "-"), "status": v}
                          for k, v in statuses.items()]}


def test_a_service_takes_the_worst_status_among_its_covering_scenarios():
    stamp = {
        "green": {"scenario_ids": ["a", "b"]},
        "red": {"scenario_ids": ["a", "c"]},
        "held": {"scenario_ids": ["a", "d"]},
        "only-held": {"scenario_ids": ["d"]},
        "odd": {"scenario_ids": ["e"]},
    }
    summary = _summary(a="passed", b="passed", c="failed", d="blocked", e="partial")
    assert service_verdicts(stamp, summary, "failed") == {
        "green": "passed",
        "red": "failed",
        "held": "blocked",       # blocked is worse than passed: it verified nothing
        "only-held": "blocked",  # the run level would call passed + blocked "passed"
        "odd": "error",          # a status the board does not know is never a pass
    }


def test_without_any_scenario_result_a_service_takes_the_status_of_the_run():
    stamp = {"switch": {"scenario_ids": ["a"]}}
    assert service_verdicts(stamp, {"status": "error", "error": "boom"}, "error") == {"switch": "error"}
    assert service_verdicts(stamp, None, "failed") == {"switch": "failed"}
    assert service_verdicts(stamp, {}, "interrupted") == {"switch": "error"}
    assert service_verdicts({}, _summary(a="passed"), "passed") == {}


# -- the store -----------------------------------------------------------------------


def test_the_board_keeps_the_run_that_finished_last():
    store = RunStore(":memory:")
    store.record_service_status("run-2", "uat", {"switch": "passed"}, "2026-12-27T10:06:00+00:00")
    # a run that finished earlier reports late (another replica, a slow commit)
    store.record_service_status("run-1", "uat", {"switch": "failed"}, "2026-12-27T10:05:00+00:00")
    assert store.service_status() == [{
        "service": "switch", "environment": "uat", "run_id": "run-2",
        "verdict": "passed", "finished_at": "2026-12-27T10:06:00+00:00",
        "build": None}]  # no run row is stored for it: the build is unknown
    store.record_service_status("run-3", "uat", {"switch": "failed", "hsm": "passed"},
                                "2026-12-27T10:07:00+00:00")
    store.record_service_status("run-4", "sit", {"switch": "blocked"}, "2026-12-27T10:08:00+00:00")
    rows = store.service_status()
    assert [(r["service"], r["environment"], r["run_id"], r["verdict"]) for r in rows] == [
        ("hsm", "uat", "run-3", "passed"),
        ("switch", "sit", "run-4", "blocked"),
        ("switch", "uat", "run-3", "failed"),
    ]
    assert [r["environment"] for r in store.service_status(service="switch")] == ["sit", "uat"]
    assert [r["service"] for r in store.service_status(environment="uat")] == ["hsm", "switch"]
    assert store.service_status(service="switch", environment="prod") == []


def test_a_run_database_from_before_the_stamp_still_opens_and_reads(tmp_path):
    path = tmp_path / "runs.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE runs (id TEXT PRIMARY KEY, status TEXT NOT NULL, environment TEXT, "
        "label TEXT, project_id TEXT, scenario_count INTEGER NOT NULL DEFAULT 0, "
        "created_at TEXT NOT NULL, started_at TEXT, completed_at TEXT, summary TEXT);"
        "INSERT INTO runs (id, status, environment, scenario_count, created_at, summary) "
        "VALUES ('old-run', 'passed', 'uat', 1, '2026-11-01T00:00:00+00:00', '{\"status\": \"passed\"}');")
    old.commit()
    old.close()

    store = RunStore(str(path))
    assert store.get("old-run")["services"] == {}
    assert store.get("old-run")["summary"] == {"status": "passed"}
    assert store.service_status() == []
    store.create("new-run", "uat", 1, services={"switch": {"scenario_ids": ["a"]}})
    assert store.get("new-run")["services"] == {"switch": {"scenario_ids": ["a"]}}
    store.close()
    again = RunStore(str(path))  # a second start alters nothing and loses nothing
    assert again.get("new-run")["services"] == {"switch": {"scenario_ids": ["a"]}}
    again.close()


# -- end to end, mock engine -----------------------------------------------------------


async def _run(**over):
    resp = await m.create_run(_req(**over))
    rec = m.RUNS[resp.run_id]
    await rec.task
    return rec


async def test_a_finished_run_is_stamped_and_filed_on_the_board(registry):
    green = await _run(service="switch")
    assert green.status == "passed"
    detail = m.run_store.get(green.id)
    assert detail["services"] == {
        "switch": {"scenario_ids": ["sc-bare", "sc-pick"], **NO_BUILD}}
    assert "services" not in detail["summary"]  # the summary is what a sign-off hashes

    red = await _run(scenario_ids=["sc-red", "sc-pick"])
    assert red.status == "failed"
    with TestClient(m.app) as c:
        rows = c.get("/services/status").json()
        assert [(r["service"], r["environment"], r["run_id"], r["verdict"]) for r in rows] == [
            ("fraud-api", "mock", red.id, "failed"),
            ("switch", "mock", red.id, "passed"),  # sc-pick passed inside the failed run
        ]
        assert all(r["finished_at"] for r in rows)
        only = c.get("/services/status", params={"service": "fraud-api"}).json()
        assert [r["service"] for r in only] == ["fraud-api"]
        assert c.get("/services/status", params={"environment": "uat"}).json() == []
        assert c.get(f"/runs/{red.id}").json()["services"].keys() == {"fraud-api", "switch"}


async def test_a_run_on_an_inline_environment_files_nothing(registry):
    env = {"name": "uat", "mode": "mock", "adapters": {}}  # the name is the document's claim
    resp = await m.create_run(m.CreateRunRequest(environment=env, scenario_ids=["sc-pick"]))
    rec = m.RUNS[resp.run_id]
    await rec.task
    assert rec.status == "passed" and rec.services  # stamped
    assert m.run_store.service_status() == []        # not filed
    # the same with a name beside the inline document
    resp = await m.create_run(m.CreateRunRequest(
        environment=env, environment_name="uat", scenario_ids=["sc-pick"]))
    await m.RUNS[resp.run_id].task
    assert m.run_store.service_status() == []


@pytest.mark.parametrize("change, filed", [
    ({}, True),
    ({"status": "cancelled"}, False),
    ({"security": True}, False),
    ({"debug": object()}, False),
    ({"status_env": None}, False),
    ({"services": {}}, False),
])
def test_which_runs_file_a_row(registry, change, filed):
    rec = m.RunRecord("r1", {"name": "uat"}, [])
    rec.status, rec.summary = "passed", _summary(a="passed")
    rec.services, rec.status_env = {"switch": {"scenario_ids": ["a"]}}, "uat"
    for key, value in change.items():
        setattr(rec, key, value)
    m._record_service_status(rec)
    assert bool(m.run_store.service_status()) is filed


def test_a_board_that_cannot_be_written_does_not_fail_the_run(registry, monkeypatch, caplog):
    rec = m.RunRecord("r1", {"name": "uat"}, [])
    rec.status, rec.summary = "passed", _summary(a="passed")
    rec.services, rec.status_env = {"switch": {"scenario_ids": ["a"]}}, "uat"

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(m.run_store, "record_service_status", broken)
    with caplog.at_level("WARNING"):
        m._record_service_status(rec)
    assert "service status board was not updated" in caplog.text


# -- phase 5: the declared build in the stamp (Decision 44) ---------------------------

BUILD = {"version": "4.2.0", "source": "pipeline 811", "set_by": "anna",
         "set_at": "2026-12-28T09:00:00+00:00"}
STAMPED = {"build": "4.2.0", "source": "pipeline 811", "set_by": "anna",
           "set_at": "2026-12-28T09:00:00+00:00"}


async def test_the_stamp_names_the_build_declared_for_the_environment_of_the_run(registry):
    registry["builds"] = {"switch": {"mock": BUILD, "uat": {**BUILD, "version": "9.9.9"}},
                          "fraud-api": {"uat": BUILD}}  # declared for another environment
    rec = await _run(scenario_ids=["sc-pick", "sc-red"])
    assert m.run_store.get(rec.id)["services"] == {
        "fraud-api": {"scenario_ids": ["sc-red"], **NO_BUILD},
        "switch": {"scenario_ids": ["sc-pick"], **STAMPED},
    }


async def test_the_stamp_is_frozen_when_the_run_starts(registry):
    registry["builds"] = {"switch": {"mock": BUILD}}
    rec = await _run(service="switch")
    registry["builds"]["switch"]["mock"] = {**BUILD, "version": "4.3.0"}  # deployed afterwards
    assert m.run_store.get(rec.id)["services"]["switch"]["build"] == "4.2.0"
    later = await _run(service="switch")
    assert m.run_store.get(later.id)["services"]["switch"]["build"] == "4.3.0"


async def test_a_run_on_an_inline_environment_has_no_build(registry):
    registry["builds"] = {"switch": {"mock": BUILD, "uat": BUILD}}
    env = {"name": "uat", "mode": "mock", "adapters": {}}
    resp = await m.create_run(m.CreateRunRequest(
        environment=env, environment_name="uat", scenario_ids=["sc-pick"]))
    await m.RUNS[resp.run_id].task
    assert m.run_store.get(resp.run_id)["services"] == {
        "switch": {"scenario_ids": ["sc-pick"], **NO_BUILD}}
    assert "services" not in registry["reads"]  # and the registry was not asked


async def test_a_run_that_covers_no_service_does_not_read_the_builds(registry):
    rec = await _run(scenario_ids=["sc-plain"])
    assert rec.services == {} and "services" not in registry["reads"]
    await _run(scenario_ids=["sc-pick"])
    assert registry["reads"].count("services") == 1  # one read a run start


@pytest.mark.parametrize("broken", ["list_down", "older"])
async def test_a_registry_that_cannot_name_the_builds_does_not_stop_the_run(
        registry, caplog, broken):
    registry["builds"] = {"switch": {"mock": BUILD}}
    if broken == "older":
        registry["route"] = False  # a scenario-service from before the registry
    else:
        registry["list_down"] = True
    with caplog.at_level("WARNING"):
        rec = await _run(scenario_ids=["sc-pick"])
    assert rec.status == "passed"
    assert m.run_store.get(rec.id)["services"] == {
        "switch": {"scenario_ids": ["sc-pick"], **NO_BUILD}}
    assert "stamped without a build" in caplog.text


def test_a_build_without_a_version_is_no_build():
    covers = {"a": ["switch"]}
    assert m._service_stamp(covers, {"switch": {"source": "ci", "set_by": "x"}}) == {
        "switch": {"scenario_ids": ["a"], **NO_BUILD}}
    assert m._service_stamp(covers, {"switch": {"version": "1"}}) == {
        "switch": {"scenario_ids": ["a"], "build": "1", "source": None,
                   "set_by": None, "set_at": None}}


# -- phase 5: the board names the build a verdict judged (Decision 48) ----------------


async def test_a_board_row_names_the_build_its_run_judged(registry):
    registry["builds"] = {"switch": {"mock": BUILD}}
    rec = await _run(scenario_ids=["sc-pick", "sc-red"])
    registry["builds"]["switch"]["mock"] = {**BUILD, "version": "4.3.0"}  # not run yet
    with TestClient(m.app) as c:
        rows = {r["service"]: r for r in c.get("/services/status").json()}
    assert rows["switch"]["build"] == "4.2.0" and rows["switch"]["run_id"] == rec.id
    assert rows["fraud-api"]["build"] is None
    assert set(rows["switch"]) == {
        "service", "environment", "run_id", "verdict", "finished_at", "build"}


def test_a_board_row_of_a_run_stamped_before_the_builds_reads_no_build():
    store = RunStore(":memory:")
    store.create("old", "uat", 1, services={"switch": {"scenario_ids": ["a"]}})
    store.record_service_status("old", "uat", {"switch": "passed"})
    store.record_service_status("gone", "sit", {"switch": "passed"})  # its run row is not stored
    assert [(r["environment"], r["build"]) for r in store.service_status("switch")] == [
        ("sit", None), ("uat", None)]


# -- phase 5: run with dependents (Decision 47) ----------------------------------------


async def test_a_run_with_dependents_runs_the_scenarios_of_the_impact_view(registry):
    registry["impact"] = {"switch": ["sc-pick", "sc-bare", "sc-red"]}
    _env, scs, label, covers = await m._resolve_run_covered(
        _req(service="switch", with_dependents=True))
    assert [s["id"] for s in scs] == ["sc-pick", "sc-bare", "sc-red"]
    assert label == "service: switch with dependents"
    assert covers == {"sc-pick": ["switch"], "sc-bare": ["switch"], "sc-red": ["fraud-api"]}
    # without the flag: the service alone, as before
    _env, scs, label, _covers = await m._resolve_run_covered(_req(service="switch"))
    assert [s["id"] for s in scs] == ["sc-pick", "sc-bare"] and label == "service: switch"


async def test_with_dependents_needs_a_service(registry):
    for other in ({}, {"scenario_ids": ["sc-pick"]}, {"project_id": "p1"}):
        with pytest.raises(HTTPException) as exc:
            await m._resolve_run_covered(_req(with_dependents=True, **other))
        assert exc.value.status_code == 400 and "with_dependents" in exc.value.detail


async def test_a_run_with_dependents_never_falls_back_to_the_service_alone(registry):
    registry["impact"] = {"switch": ["sc-pick"]}
    registry["impact_route"] = False  # a registry from before phase 5
    with pytest.raises(HTTPException) as exc:
        await m._resolve_run_covered(_req(service="switch", with_dependents=True))
    assert exc.value.status_code == 502 and "no impact route" in exc.value.detail
    registry["impact_route"] = True
    with pytest.raises(HTTPException) as exc:
        await m._resolve_run_covered(_req(service="ghost", with_dependents=True))
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:  # registered, nothing covers it or a dependent
        await m._resolve_run_covered(_req(service="idle", with_dependents=True))
    assert exc.value.status_code == 400 and "or a service that depends on it" in exc.value.detail


async def test_a_schedule_keeps_the_flag_and_resolves_the_dependents_at_each_firing(registry):
    registry["impact"] = {"switch": ["sc-pick", "sc-red"]}
    sched = {"kind": "run", "label": "switch and dependents",
             "request": {"service": "switch", "with_dependents": True,
                         "environment_name": "mock"}}
    run_id = await m._trigger_schedule(sched)
    await m.RUNS[run_id].task
    assert sorted(m.run_store.get(run_id)["services"]) == ["fraud-api", "switch"]
    registry["impact"]["switch"] = ["sc-pick"]  # the dependency was removed since
    run_id = await m._trigger_schedule(sched)
    await m.RUNS[run_id].task
    assert sorted(m.run_store.get(run_id)["services"]) == ["switch"]


def test_a_schedule_with_the_flag_and_no_service_is_refused_when_saved(registry):
    with TestClient(m.app) as c:
        bad = c.post("/schedules", json={
            "label": "x", "interval_sec": 3600,
            "request": {"with_dependents": True, "environment_name": "mock"}})
        assert bad.status_code == 400 and "with_dependents" in bad.json()["detail"]


async def test_the_answer_says_that_the_dependents_were_taken(registry):
    """An orchestrator from before the flag ignores it and answers without
    the key: the page reads the echo to know which run it started."""
    registry["impact"] = {"switch": ["sc-pick"]}
    wide = await m.create_run(_req(service="switch", with_dependents=True))
    await m.RUNS[wide.run_id].task
    assert wide.with_dependents is True
    plain = await m.create_run(_req(service="switch"))
    await m.RUNS[plain.run_id].task
    assert plain.with_dependents is False
