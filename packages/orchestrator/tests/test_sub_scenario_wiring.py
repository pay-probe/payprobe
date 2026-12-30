"""ADR-0022 item 23: a run wires the steps of ``call`` sub-scenarios.

``PAYPROBE_WIRE_SUB_SCENARIOS`` is off by default. Off, a step inside a
sub-scenario keeps its catalog target, as it always did. On, the four attach
passes treat it like a scenario's own step: the connection it picked, the
default of its type, a group, a pinned environment, a message format.

The registry is a fake ``_http_get_json``. The last tests run through the real
engine against two listeners on loopback, so the bytes say where a step went.
"""
import copy
import os

os.environ["DISABLE_SCHEDULER"] = "1"

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from orchestrator.api import main as m  # noqa: E402
from orchestrator.api.run_store import RunStore  # noqa: E402
from worker.adapters.tcp.responder import TcpResponder  # noqa: E402

CONNECTIONS = [
    {"name": "sw_auth", "adapter": "tcp", "protocol": "iso8583", "host": "10.0.1.50",
     "port": 7001, "service": "switch", "default": True},
    {"name": "iss_a", "adapter": "tcp", "protocol": "iso8583", "host": "10.0.3.1",
     "port": 7101, "service": "issuer-a"},
    {"name": "iss_b", "adapter": "tcp", "protocol": "iso8583", "host": "10.0.3.2",
     "port": 7102, "service": "issuer-b"},
    {"name": "fraud_http", "adapter": "http", "base_url": "http://fraud.test",
     "service": "fraud-api"},
    {"name": "http_default", "adapter": "http", "base_url": "http://gateway.test",
     "service": "gateway", "default": True},
]
GROUPS = [
    {"id": "grp-issuers", "name": "issuers",
     "members": [{"connection": "iss_a"}, {"connection": "iss_b"}]},
]
BINARY = {"id": "binary-dialect", "protocol": "iso8583", "definition": {
    "encoding": "ascii", "bitmap_encoding": "binary",
    "fields": {"2": {"name": "PAN", "len_type": "llvar", "length": 19, "type": "n"}},
    "presence": {"0200": {"mandatory": ["2"]}}}}
PLAIN = {"id": "plain-dialect", "protocol": "iso8583", "definition": {
    "encoding": "ascii", "fields": {"2": {"name": "PAN", "len_type": "llvar", "length": 19,
                                          "type": "n"}}}}
STAGING = {"name": "staging", "adapters": {"iss_a": {"adapter": "tcp", "host": "stg.test",
                                                      "port": 7900}}}


def action(step_id, target="tcp_iso8583", connection=None, **extra):
    step = {"id": step_id, "kind": "action", "target": target, "action": "send_0200",
            "payload": {"amount": 100, "pan": "4111111111111111"}, "config": {}}
    if connection:
        step["config"]["connection"] = connection
    step.update(extra)
    return step


def call(step_id, scenario_id):
    return {"id": step_id, "kind": "call", "target": "", "config": {"scenario_id": scenario_id}}


def scenario(sid, *steps):
    return {"id": sid, "name": sid, "steps": list(steps)}


class World:
    """What scenario-service would answer."""

    def __init__(self) -> None:
        self.connections = copy.deepcopy(CONNECTIONS)
        self.scenarios: dict[str, dict] = {}
        self.formats = {"binary-dialect": BINARY, "plain-dialect": PLAIN}

    def save(self, *docs: dict) -> None:
        for doc in docs:
            self.scenarios[doc["id"]] = doc

    async def get(self, url: str):
        path = url.split("://", 1)[-1].split("/", 1)[-1].split("?", 1)[0]
        parts = path.split("/")
        if path == "connections":
            return copy.deepcopy(self.connections)
        if path == "participant-groups":
            return copy.deepcopy(GROUPS)
        if parts[0] == "connections" and len(parts) == 2:
            for doc in self.connections:
                if doc["name"] == parts[1]:
                    return copy.deepcopy(doc)
        if parts[0] == "scenarios" and len(parts) == 2 and parts[1] in self.scenarios:
            return copy.deepcopy(self.scenarios[parts[1]])
        if parts[0] == "formats" and len(parts) == 2 and parts[1] in self.formats:
            return copy.deepcopy(self.formats[parts[1]])
        if parts[0] == "environments" and len(parts) == 2 and parts[1] == "staging":
            return copy.deepcopy(STAGING)
        request = httpx.Request("GET", url)
        raise httpx.HTTPStatusError(
            "HTTP 404", request=request,
            response=httpx.Response(404, json={"detail": "Not Found"}, request=request))


@pytest.fixture()
def world(monkeypatch):
    w = World()
    monkeypatch.setattr(m, "_http_get_json", w.get)
    monkeypatch.setattr(m, "run_store", RunStore(":memory:"))
    monkeypatch.setattr(m, "_SUB_SCENARIO_NOTICES", set())
    return w


@pytest.fixture()
def on(monkeypatch):
    monkeypatch.setattr(m, "_WIRE_SUB_SCENARIOS", True)


def _env():
    return {"name": "inline", "mode": "mock", "adapters": {}}


async def _build(*ids, **over):
    """``(env, scenarios, covers)`` of a run of these saved scenarios."""
    env, scs, _label, covers = await m._resolve_run_covered(
        m.CreateRunRequest(scenario_ids=list(ids), environment=_env(), **over))
    return env, scs, covers


def _sub(scs, sid, parent=0):
    return scs[parent]["subflows"][sid]


# -- the setting ---------------------------------------------------------------------


def test_the_setting_is_off_unless_an_installation_turns_it_on():
    if os.environ.get("PAYPROBE_WIRE_SUB_SCENARIOS") is None:
        assert m._WIRE_SUB_SCENARIOS is False
    else:
        pytest.skip("PAYPROBE_WIRE_SUB_SCENARIOS is set in this environment")


def test_the_system_route_says_how_the_orchestrator_is_set(monkeypatch):
    from fastapi.testclient import TestClient

    with TestClient(m.app) as client:
        monkeypatch.setattr(m, "_WIRE_SUB_SCENARIOS", False)
        assert client.get("/system").json()["runtime"]["sub_scenarios_wired"] is False
        monkeypatch.setattr(m, "_WIRE_SUB_SCENARIOS", True)
        assert client.get("/system").json()["runtime"]["sub_scenarios_wired"] is True


async def test_off_a_sub_scenario_is_run_as_it_is_stored(world):
    """Every kind of wiring a step can ask for, and none of it applied."""
    stored = scenario(
        "sub",
        action("picked", target="http", connection="fraud_http"),
        action("bare"),
        action("grouped", connection="issuers"),
        action("pinned", connection="iss_a", environment_override="staging"),
        action("dialect", connection="iss_b",
               payload={"message_format_id": "binary-dialect", "mti": "0200", "values": {}}),
        action("ghost", payload={"message_format_id": "no-such-format"}))
    world.save(scenario("parent", call("c1", "sub")), stored)
    env, scs, covers = await _build("parent")
    assert _sub(scs, "sub") == stored
    assert env["adapters"] == {}
    assert covers == {}


def _notices(caplog):
    return [r.getMessage() for r in caplog.records if "PAYPROBE_WIRE_SUB_SCENARIOS" in r.getMessage()]


async def test_off_the_log_says_once_what_the_setting_would_change(world, caplog):
    world.save(scenario("parent", call("c1", "sub")),
               scenario("sub", action("picked", target="http", connection="fraud_http"),
                        action("bare"), action("grpc", target="grpc"),
                        {"id": "typed", "kind": "http", "config": {"url": "http://x.test"}}))
    with caplog.at_level("WARNING", logger="orchestrator"):
        await _build("parent")
        await _build("parent")  # the nightly run of the same scenarios
    (line,) = _notices(caplog)
    assert line.startswith("2 step(s) of call sub-scenarios keep their catalog target")
    assert "step 'picked' of 'sub' dials 'http', not 'fraud_http'" in line
    assert "step 'bare' of 'sub' dials 'tcp_iso8583', not 'sw_auth'" in line
    assert "grpc" not in line and "typed" not in line  # nothing would change for them
    assert "is registered" not in line  # both names are connections of the registry

    world.save(scenario("sub", action("other", connection="iss_a")))  # another finding
    with caplog.at_level("WARNING", logger="orchestrator"):
        await _build("parent")
    assert len(_notices(caplog)) == 2


async def test_off_the_log_marks_a_pick_that_names_no_registered_connection(world, caplog):
    """Nothing ever used the picks inside sub-scenarios, so one may name a
    connection that was deleted since, or a group. The line says which."""
    world.save(scenario("parent", call("c1", "sub")),
               scenario("sub", action("gone", connection="deleted_since"),
                        action("grouped", connection="issuers"),
                        action("fine", connection="iss_a")))
    with caplog.at_level("WARNING", logger="orchestrator"):
        await _build("parent")
    (line,) = _notices(caplog)
    mark = " (no connection of that name is registered)"
    assert f"not 'deleted_since'{mark}" in line and f"not 'issuers'{mark}" in line
    assert "not 'iss_a'" in line and f"not 'iss_a'{mark}" not in line


async def test_off_the_log_follows_the_other_settings_of_this_orchestrator(
    world, caplog, monkeypatch,
):
    """With default-connection resolution off a bare step would not move, so
    it is not named. A pick is named either way."""
    monkeypatch.setattr(m, "_DEFAULT_CONNECTION_RESOLUTION", False)
    world.save(scenario("parent", call("c1", "sub")),
               # its own pick makes the build read the connections, defaults included
               scenario("reads", action("p1", connection="iss_b"), call("c1", "sub")),
               scenario("sub", action("bare"), action("picked", connection="iss_a")))
    for parent in ("parent", "reads"):
        monkeypatch.setattr(m, "_SUB_SCENARIO_NOTICES", set())
        caplog.clear()
        with caplog.at_level("WARNING", logger="orchestrator"):
            await _build(parent)
        (line,) = _notices(caplog)
        assert line.startswith("1 step(s)") and "'picked'" in line and "'bare'" not in line


async def test_the_log_is_quiet_when_nothing_would_change_and_when_the_setting_is_on(
    world, caplog, monkeypatch,
):
    world.save(scenario("plain", action("s1", connection="iss_a")),
               scenario("parent", call("c1", "sub")),
               scenario("sub", action("s1", target="grpc")))
    with caplog.at_level("WARNING", logger="orchestrator"):
        await _build("plain", "parent")
    assert _notices(caplog) == []

    monkeypatch.setattr(m, "_WIRE_SUB_SCENARIOS", True)
    world.save(scenario("sub", action("s1", connection="iss_b")))
    with caplog.at_level("WARNING", logger="orchestrator"):
        await _build("parent")
    assert _notices(caplog) == []


# -- one step at a time, on ----------------------------------------------------------


async def test_a_step_goes_to_the_connection_it_picked(world, on):
    world.save(scenario("parent", call("c1", "sub")),
               scenario("sub", action("s1", target="http", connection="fraud_http")))
    env, scs, covers = await _build("parent")
    step = _sub(scs, "sub")["steps"][0]
    assert step["target"] == "fraud_http"
    assert step["config"]["_catalog_target"] == "http"  # the report still shows the step type
    assert env["adapters"]["fraud_http"]["base_url"] == "http://fraud.test"
    assert "service" not in env["adapters"]["fraud_http"]  # registry metadata stays behind
    assert covers == {"parent": ["fraud-api"]}


async def test_a_step_with_no_pick_goes_to_the_default_of_its_own_type(world, on):
    """Two defaults are registered. A bare ``http`` step takes the HTTP one;
    read a second time, its new target would look like an ISO 8583 step."""
    world.save(scenario("parent", call("c1", "sub")),
               scenario("sub", action("web", target="http"), action("iso")))
    env, scs, covers = await _build("parent")
    web, iso = _sub(scs, "sub")["steps"]
    assert (web["target"], web["config"]["_catalog_target"]) == ("http_default", "http")
    assert (iso["target"], iso["config"]["_catalog_target"]) == ("sw_auth", "tcp_iso8583")
    assert set(env["adapters"]) == {"http_default", "sw_auth"}
    assert covers == {"parent": ["gateway", "switch"]}


async def test_a_step_that_picked_a_group_reaches_every_member(world, on):
    world.save(scenario("parent", call("c1", "sub")),
               scenario("sub", action("s1", connection="issuers")))
    env, scs, covers = await _build("parent")
    assert _sub(scs, "sub")["steps"][0]["target"] == "issuers"
    group = env["adapters"]["issuers"]
    assert group["adapter"] == "group"
    assert [mem["connection"] for mem in group["members"]] == ["iss_a", "iss_b"]
    assert covers == {"parent": ["issuer-a", "issuer-b"]}


async def test_a_step_pinned_to_another_environment_uses_its_values(world, on):
    world.save(scenario("parent", call("c1", "sub")),
               scenario("sub", action("s1", connection="iss_a", environment_override="staging")))
    env, scs, covers = await _build("parent")
    step = _sub(scs, "sub")["steps"][0]
    assert step["target"] == "iss_a@staging"
    assert step["config"]["_environment_override"] == "staging"
    assert step["config"]["_catalog_target"] == "tcp_iso8583"
    assert env["adapters"]["iss_a@staging"]["host"] == "stg.test"
    assert covers == {"parent": ["issuer-a"]}  # the pin changes the values, not the connection


async def test_a_step_that_names_a_message_format_packs_with_it(world, on, monkeypatch):
    monkeypatch.setattr(m, "_ISO8583_FORMAT_ENCODING", True)
    payload = {"message_format_id": "binary-dialect", "mti": "0200", "values": {}}
    world.save(scenario("parent", call("c1", "sub")),
               scenario("sub", action("s1", connection="iss_a", payload=payload)))
    env, scs, _covers = await _build("parent")
    step = _sub(scs, "sub")["steps"][0]
    assert step["payload"]["fields"] == BINARY["definition"]["fields"]
    assert step["payload"]["presence"] == BINARY["definition"]["presence"]
    encoding = env["adapters"]["iss_a"]["encoding"]  # the socket decodes with it too
    assert (encoding["bitmap"], encoding["text"]) == ("binary", "ascii")


async def test_a_format_that_cannot_be_read_stops_the_run_like_in_a_scenario(world, on):
    world.save(scenario("parent", call("c1", "sub")),
               scenario("sub", action("s1", payload={"message_format_id": "no-such-format"})))
    with pytest.raises(HTTPException) as exc:
        await _build("parent")
    assert exc.value.status_code == 404 and "no-such-format" in exc.value.detail


async def test_a_scenario_and_its_sub_scenario_cannot_need_two_encodings_on_one_socket(
    world, on, monkeypatch,
):
    monkeypatch.setattr(m, "_ISO8583_FORMAT_ENCODING", True)

    def step(step_id, fid):
        return action(step_id, connection="iss_a",
                      payload={"message_format_id": fid, "mti": "0200", "values": {}})

    world.save(scenario("parent", step("p1", "binary-dialect"), call("c1", "sub")),
               scenario("sub", step("s1", "plain-dialect")))
    with pytest.raises(HTTPException) as exc:
        await _build("parent")
    assert exc.value.status_code == 400 and "different wire encodings" in exc.value.detail


# -- which documents, and how often --------------------------------------------------


async def test_a_sub_scenario_shared_by_many_scenarios_is_wired_once(world, on):
    """Two parents and a data-driven run of three rows hang the same document
    under five scenarios. Wired five times, the step would lose its catalog
    target and a bare ``http`` step would end on the ISO 8583 default."""
    world.save(scenario("a", call("c1", "sub")), scenario("b", call("c1", "sub")),
               scenario("sub", action("picked", target="http", connection="fraud_http"),
                        action("web", target="http")))
    env, scs, covers = await _build("a", "b", dataset=[{"n": 1}, {"n": 2}, {"n": 3}])
    assert len(scs) == 6
    for sc in scs:
        picked, web = sc["subflows"]["sub"]["steps"]
        assert (picked["target"], picked["config"]["_catalog_target"]) == ("fraud_http", "http")
        assert (web["target"], web["config"]["_catalog_target"]) == ("http_default", "http")
    assert set(env["adapters"]) == {"fraud_http", "http_default"}
    assert covers == {f"{p}#r{i}": ["fraud-api", "gateway"] for p in "ab" for i in (1, 2, 3)}


async def test_a_sub_scenario_reached_through_another_one_is_wired(world, on):
    world.save(scenario("parent", call("c1", "mid")),
               scenario("mid", action("m1", connection="iss_a"), call("c2", "leaf")),
               scenario("leaf", action("l1", connection="iss_b")))
    env, scs, covers = await _build("parent")
    assert _sub(scs, "mid")["steps"][0]["target"] == "iss_a"
    assert _sub(scs, "leaf")["steps"][0]["target"] == "iss_b"
    assert {"iss_a", "iss_b"} <= set(env["adapters"])
    assert covers == {"parent": ["issuer-a", "issuer-b"]}


async def test_a_scenario_that_calls_itself_is_wired_and_the_build_ends(world, on):
    world.save(scenario("loop", action("s1", connection="iss_a"), call("c1", "loop")))
    env, scs, covers = await _build("loop")
    assert scs[0]["steps"][0]["target"] == "iss_a"
    again = _sub(scs, "loop")["steps"][0]
    assert (again["target"], again["config"]["_catalog_target"]) == ("iss_a", "tcp_iso8583")
    assert covers == {"loop": ["issuer-a"]}


async def test_the_stamp_names_only_what_a_scenario_itself_can_reach(world, on):
    """Every sub-scenario of the run hangs under every scenario of it. The
    stamp follows the calls, so ``a`` is not credited with what only ``b``
    calls."""
    world.save(scenario("a", call("c1", "sub-a")), scenario("b", call("c1", "sub-b")),
               scenario("sub-a", action("s1", connection="iss_a")),
               scenario("sub-b", action("s1", connection="iss_b")))
    _env_, scs, covers = await _build("a", "b")
    assert set(scs[0]["subflows"]) == {"sub-a", "sub-b"}
    assert covers == {"a": ["issuer-a"], "b": ["issuer-b"]}


async def test_the_fixtures_of_a_run_are_wired_the_same_way(world, on):
    world.save(scenario("seed", call("c1", "sub")),
               scenario("sub", action("s1", target="http", connection="fraud_http")))
    env = _env()
    fixtures = await m._resolve_run_fixtures(
        m.CreateRunRequest(fixtures={"before": ["seed"]}, environment=env), env)
    step = fixtures["before"][0]["subflows"]["sub"]["steps"][0]
    assert step["target"] == "fraud_http" and "fraud_http" in env["adapters"]


def test_the_walker_gives_each_document_once_and_only_the_level_the_worker_reads(on):
    shared = scenario("sub", action("s1"))
    deeper = scenario("deeper", action("d1"))
    shared["subflows"] = {"deeper": deeper}  # no worker reads a map below the first
    a = {**scenario("a"), "subflows": {"sub": shared}}
    b = {**scenario("b"), "subflows": {"sub": shared, "broken": "not a document"}}
    docs = m._wired_documents([a, b, scenario("c")])
    assert [d["id"] for d in docs] == ["a", "sub", "b", "c"]


def test_off_the_walker_gives_the_scenarios_and_nothing_else():
    a = {**scenario("a"), "subflows": {"sub": scenario("sub", action("s1"))}}
    scenarios = [a]
    assert m._wired_documents(scenarios) is scenarios


# -- load runs keep their refusals -----------------------------------------------------


async def _load_build(world, sub_step, **conn):
    world.connections.append({"name": "risky", **conn})
    world.save(scenario("parent", call("c1", "sub")), scenario("sub", sub_step))
    env, scs, _label = await m._resolve_run(
        m.CreateRunRequest(scenario_ids=["parent"],
                           environment={"name": "inline", "mode": "real", "adapters": {}}))
    return env, scs


async def test_a_provider_connection_inside_a_sub_scenario_is_refused_under_load(world, on):
    env, scs = await _load_build(
        world, action("s1", target="http", connection="risky"),
        adapter="http", base_url="https://api.provider.test", external=True)
    assert env["adapters"]["risky"]["external"] is True  # the run would dial it
    with pytest.raises(HTTPException) as exc:
        await m._refuse_external_load_targets(env, scs)
    assert exc.value.status_code == 400 and "'risky'" in exc.value.detail


async def test_a_database_probe_inside_a_sub_scenario_is_refused_under_load(world, on):
    env, scs = await _load_build(
        world, action("s1", target="db_probe_core", connection="risky"),
        adapter="db_probe_core", engine="sqlite", path=":memory:")
    with pytest.raises(HTTPException) as exc:
        await m._refuse_external_load_targets(env, scs)
    assert exc.value.status_code == 400 and "database probes" in exc.value.detail

    world.connections[-1]["load_ok"] = True  # accepted on the connection: the run may start
    world.scenarios.clear()
    env, scs = await _load_build(
        world, action("s1", target="db_probe_core", connection="risky"),
        adapter="db_probe_core", engine="sqlite", path=":memory:", load_ok=True)
    await m._refuse_external_load_targets(env, scs)


async def test_off_a_load_run_is_judged_by_what_it_dials(world):
    """Off, the pick inside the sub-scenario is not used: the connection is
    not in the run, so there is nothing to refuse."""
    env, scs = await _load_build(
        world, action("s1", target="http", connection="risky"),
        adapter="http", base_url="https://api.provider.test", external=True)
    assert "risky" not in env["adapters"]
    await m._refuse_external_load_targets(env, scs)


# -- through the engine, on real sockets -----------------------------------------------


@pytest.fixture
async def listeners():
    """Two ISO 8583 listeners on loopback: the environment's own adapter and
    the connection a sub-scenario step picked."""
    rule = {"protocol": "iso8583", "default": {"echo": ["11", "37"], "set": {"39": "00"}}}
    inline, picked = TcpResponder(dict(rule)), TcpResponder(dict(rule))
    ports = (await inline.start(), await picked.start())
    yield inline, picked, ports
    await inline.stop()
    await picked.stop()


def _tcp(port: int) -> dict:
    return {"adapter": "tcp", "protocol": "iso8583", "host": "127.0.0.1", "port": port,
            "sign_on": {"enabled": False}, "reconnect": {"enabled": False},
            "response_timeout_sec": 2, "connect_timeout_sec": 2}


def _sent(responder) -> int:
    """Requests of a run: the 0800 echo of a health check is not one."""
    return len([msg for msg in responder.received if msg.get("mti") != "0800"])


async def _run_over_sockets(world, listeners):
    _inline, _picked, (inline_port, picked_port) = listeners
    world.connections.append({"name": "issuer", **_tcp(picked_port), "service": "issuer-a"})
    step = action("s1", connection="issuer")
    step["assertions"] = [{"field": "response_code", "operator": "eq", "expected": "00"}]
    world.save(scenario("parent", call("c1", "sub")), scenario("sub", step))
    env = {"name": "inline", "mode": "real", "adapters": {"tcp_iso8583": _tcp(inline_port)}}
    resp = await m.create_run(m.CreateRunRequest(scenario_ids=["parent"], environment=env))
    rec = m.RUNS[resp.run_id]
    await rec.task
    return rec


async def test_a_pick_that_names_nothing_fails_the_step_once_it_is_wired(
    world, listeners, monkeypatch,
):
    """Off, a stale pick inside a sub-scenario is not read and the step
    passes on the environment's adapter. On, the step is pointed at a name
    that no adapter carries: it fails, as it would in a scenario."""
    inline, picked, (inline_port, _picked_port) = listeners
    step = action("s1", connection="deleted_since")
    step["assertions"] = [{"field": "response_code", "operator": "eq", "expected": "00"}]
    world.save(scenario("parent", call("c1", "sub")), scenario("sub", step))

    async def run():
        env = {"name": "inline", "mode": "real", "adapters": {"tcp_iso8583": _tcp(inline_port)}}
        resp = await m.create_run(m.CreateRunRequest(scenario_ids=["parent"], environment=env))
        rec = m.RUNS[resp.run_id]
        await rec.task
        return rec

    assert (await run()).status == "passed" and _sent(inline) == 1
    monkeypatch.setattr(m, "_WIRE_SUB_SCENARIOS", True)
    rec = await run()
    assert rec.status == "failed"
    assert (_sent(inline), _sent(picked)) == (1, 0)  # nothing more was sent anywhere
    call_step = m.run_store.get(rec.id)["summary"]["scenarios"][0]["steps"][0]
    assert "deleted_since" in str(call_step.get("error"))


async def test_off_the_step_dials_the_adapter_of_the_environment(world, listeners):
    inline, picked, _ports = listeners
    rec = await _run_over_sockets(world, listeners)
    assert rec.status == "passed"
    assert (_sent(inline), _sent(picked)) == (1, 0)
    assert m.run_store.get(rec.id)["services"] == {}


async def test_on_the_step_dials_the_connection_it_picked(world, on, listeners):
    inline, picked, _ports = listeners
    rec = await _run_over_sockets(world, listeners)
    assert rec.status == "passed"
    assert (_sent(inline), _sent(picked)) == (0, 1)
    assert list(m.run_store.get(rec.id)["services"]) == ["issuer-a"]
