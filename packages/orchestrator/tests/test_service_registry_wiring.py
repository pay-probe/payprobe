"""ADR-0022: the run and the service registry index agree on what a step reaches.

Which connection a step reaches is decided in one module,
``payprobe_common.connection_resolution``. The orchestrator applies it when
it builds a run; scenario-service applies it when it answers "which scenarios
cover this service". The parity test below runs the real attach functions
and the pure function over one fixture set and compares, step by step.

Second subject: ``service`` on a connection is registry membership. No
worker-shaped configuration may carry it.
"""
import copy
import os

os.environ["DISABLE_SCHEDULER"] = "1"

import pytest  # noqa: E402

from orchestrator.api import main as m  # noqa: E402
from payprobe_common import connection_resolution as resolution  # noqa: E402

CONNECTIONS = [
    {"name": "sw_auth", "adapter": "tcp", "protocol": "iso8583", "host": "10.0.1.50",
     "port": 7001, "service": "switch", "default": True,
     "environment_overrides": {"uat": {"host": "10.9.1.50"}}},
    {"name": "sw_backup", "adapter": "tcp", "protocol": "iso8583", "host": "10.0.1.51",
     "port": 7001, "service": "switch"},
    {"name": "hsm_cmd", "adapter": "tcp", "protocol": "header_echo", "host": "10.0.2.10",
     "port": 1500, "service": "hsm", "default": True},
    {"name": "iss_a", "adapter": "tcp", "protocol": "iso8583", "host": "10.0.3.1",
     "port": 7101, "service": "issuer-a"},
    {"name": "iss_b", "adapter": "tcp", "protocol": "iso8583", "host": "10.0.3.2",
     "port": 7102, "service": "issuer-b"},
    {"name": "iss_off", "adapter": "tcp", "protocol": "iso8583", "host": "10.0.3.3",
     "port": 7103, "service": "issuer-c", "disabled": True},
    {"name": "fraud_http", "adapter": "http", "base_url": "http://fraud.test",
     "service": "fraud-api"},  # http has no default connection in this set
    {"name": "listen_iss", "adapter": "tcp", "protocol": "iso8583", "port": 7200,
     "mode": "inbound", "service": "issuer-a", "description": "stand-in"},
]

GROUPS = [
    {"id": "grp-issuers", "name": "issuers",
     "members": [{"connection": "iss_a"}, {"connection": "iss_b", "weight": 3},
                 {"connection": "iss_off"}, {"connection": "not_registered"}]},
    {"id": "grp-dead", "name": "dead",
     "members": [{"connection": "iss_off"}]},  # no usable member: builds no adapter
]


def _step(step_id, target="tcp_iso8583", connection=None, kind="action", **config):
    cfg = dict(config)
    if connection:
        cfg["connection"] = connection
    return {"id": step_id, "kind": kind, "target": target, "action": "send", "config": cfg}


SCENARIOS = [
    {"id": "sc1", "steps": [
        _step("picked", connection="sw_backup"),
        _step("bare_iso"),                              # default of tcp/iso8583
        _step("bare_hsm", target="hsm"),                # default of tcp/header_echo
        _step("bare_http", target="http"),              # no default for http
        _step("bare_grpc", target="grpc"),              # no grpc connection at all
        _step("group_by_name", connection="issuers"),
        _step("group_by_id", connection="grp-issuers"),
        _step("group_dead", connection="dead"),
        _step("ghost", connection="named_nowhere"),
        _step("disabled_pick", connection="iss_off"),   # a direct pick is not rotation
        _step("typed_url", kind="http", target="", url="http://fraud.test/score"),
        _step("call", kind="call", target="", scenario_id="sc2"),
        _step("code", kind="code", target=""),
    ]},
]


@pytest.fixture()
def registry(monkeypatch):
    by_name = {c["name"]: c for c in CONNECTIONS}

    async def fake_get(url):
        if url.endswith("/connections"):
            return copy.deepcopy(CONNECTIONS)
        if url.endswith("/participant-groups"):
            return copy.deepcopy(GROUPS)
        name = url.rsplit("/", 1)[-1]
        if "/connections/" in url and name in by_name:
            return copy.deepcopy(by_name[name])
        raise RuntimeError(f"404 {url}")

    monkeypatch.setattr(m, "_http_get_json", fake_get)
    return by_name


def _groups_index() -> dict:
    """Groups keyed by name and id, as ``_load_groups_index`` keys them."""
    idx = {}
    for g in GROUPS:
        idx[g["name"]] = g
        idx[g["id"]] = g
    return idx


def _reached_by_the_run(step: dict, env: dict, names: set[str]) -> list[str]:
    """The registered connections the attached step dispatches to."""
    if step.get("kind", "action") != "action":
        return []
    target = step["target"]
    adapter = env["adapters"].get(target)
    if isinstance(adapter, dict) and adapter.get("adapter") == "group":
        return sorted({mem["connection"] for mem in adapter["members"]})
    return [target] if target in names and target in env["adapters"] else []


async def test_the_run_and_the_index_name_the_same_connections_for_every_step(registry):
    scenarios = copy.deepcopy(SCENARIOS)
    env = {"mode": "real", "adapters": {}}
    await m._attach_connections(env, scenarios, "uat")
    await m._attach_groups(env, scenarios)

    names = set(registry)
    expected = {
        "picked": ["sw_backup"],
        "bare_iso": ["sw_auth"],
        "bare_hsm": ["hsm_cmd"],
        "bare_http": [],
        "bare_grpc": [],
        "group_by_name": ["iss_a", "iss_b"],
        "group_by_id": ["iss_a", "iss_b"],
        "group_dead": [],
        "ghost": [],
        "disabled_pick": ["iss_off"],
        "typed_url": [],
        "call": [],
        "code": [],
    }
    original = {s["id"]: s for s in SCENARIOS[0]["steps"]}
    for step in scenarios[0]["steps"]:
        ran = _reached_by_the_run(step, env, names)
        indexed = sorted(resolution.step_connections(original[step["id"]], registry, _groups_index()))
        assert ran == indexed == expected[step["id"]], (step["id"], ran, indexed)


async def test_with_sub_scenarios_wired_the_two_agree_on_the_steps_of_a_sub_scenario_too(
    registry, monkeypatch,
):
    """The index reads a ``call`` node as what its sub-scenario's steps reach
    (``via: "call"``). With ``PAYPROBE_WIRE_SUB_SCENARIOS`` on the run wires
    those steps by the same rule, so the forecast holds (ADR-0022 item 23)."""
    monkeypatch.setattr(m, "_WIRE_SUB_SCENARIOS", True)
    sub = copy.deepcopy(SCENARIOS[0])
    parent = {"id": "parent", "name": "calls it", "subflows": {sub["id"]: sub}, "steps": [
        {"id": "go", "kind": "call", "target": "", "config": {"scenario_id": sub["id"]}}]}
    env = {"mode": "real", "adapters": {}}
    await m._attach_connections(env, [parent], "uat")
    await m._attach_groups(env, [parent])

    names = set(registry)
    original = {s["id"]: s for s in SCENARIOS[0]["steps"]}
    reached = set()
    for step in sub["steps"]:
        ran = _reached_by_the_run(step, env, names)
        indexed = sorted(resolution.step_connections(original[step["id"]], registry, _groups_index()))
        assert ran == indexed, (step["id"], ran, indexed)
        reached |= set(ran)
    assert reached == {"sw_backup", "sw_auth", "hsm_cmd", "iss_a", "iss_b", "iss_off"}

    # off, none of it: the sub-scenario is run as it is stored
    monkeypatch.setattr(m, "_WIRE_SUB_SCENARIOS", False)
    sub = copy.deepcopy(SCENARIOS[0])
    parent["subflows"] = {sub["id"]: sub}
    env = {"mode": "real", "adapters": {}}
    await m._attach_connections(env, [parent], "uat")
    await m._attach_groups(env, [parent])
    assert sub == SCENARIOS[0] and env["adapters"] == {}


async def test_with_default_resolution_off_the_index_can_be_told_so(registry, monkeypatch):
    """The index assumes the default flag. A caller that knows the flag is off
    (the orchestrator, for the run stamp of phase 2) passes it."""
    monkeypatch.setattr(m, "_DEFAULT_CONNECTION_RESOLUTION", False)
    scenarios = copy.deepcopy(SCENARIOS)
    env = {"mode": "real", "adapters": {}}
    await m._attach_connections(env, scenarios, None)
    bare = next(s for s in scenarios[0]["steps"] if s["id"] == "bare_iso")
    assert bare["target"] == "tcp_iso8583"  # left on the environment's adapter
    original = SCENARIOS[0]["steps"][1]
    assert resolution.step_connections(original, registry, {}, default_resolution=False) == []
    assert resolution.step_connections(original, registry, {}) == ["sw_auth"]


async def test_no_worker_configuration_carries_the_service_key(registry):
    scenarios = copy.deepcopy(SCENARIOS)
    env = {"mode": "real", "adapters": {}}
    await m._attach_connections(env, scenarios, "uat")
    await m._attach_groups(env, scenarios)
    assert env["adapters"]["sw_backup"]["host"] == "10.0.1.51"   # a picked connection
    assert env["adapters"]["sw_auth"]["host"] == "10.9.1.50"     # a type default, uat values
    assert env["adapters"]["issuers"]["members"][0]["config"]["host"] == "10.0.3.1"

    def keys(node, path="adapters"):
        if isinstance(node, dict):
            for k, v in node.items():
                yield f"{path}.{k}"
                yield from keys(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                yield from keys(v, f"{path}[{i}]")

    carrying = [p for p in keys(env["adapters"]) if p.endswith(".service")]
    assert carrying == []


async def test_a_listener_built_from_an_inbound_connection_carries_no_service_key(registry):
    config = await m._participant_listen_config({"trigger": {"connection": "listen_iss"}}, None)
    assert config["port"] == 7200
    assert "service" not in config


async def test_a_step_of_an_adapter_of_its_own_is_not_sent_to_the_iso_default(registry):
    """Found with ADR-0022 phase 3: a target no family names fell through to
    ``tcp/iso8583``, so a bare ``insight`` step (the scenario ``predict`` step
    of ADR-0005) was re-pointed at the default ISO 8583 connection. The same
    fall-through was fixed for ``nats`` and ``kafka`` on 2026-12-02."""
    scenarios = [{"id": "sc1", "steps": [
        _step("predict", target="insight"), _step("tool", target="mcp"), _step("bare_iso"),
    ]}]
    env = {"mode": "real", "adapters": {"insight": {"adapter": "insight"}}}
    await m._attach_connections(env, scenarios, None)
    targets = {s["id"]: s["target"] for s in scenarios[0]["steps"]}
    assert targets == {"predict": "insight", "tool": "mcp", "bare_iso": "sw_auth"}
    by_name = {c["name"]: c for c in CONNECTIONS}
    assert resolution.step_connections(_step("predict", target="insight"), by_name, {}) == []


def test_the_type_keys_the_orchestrator_uses_are_the_shared_ones():
    assert m._conn_type_key is resolution.conn_type_key
    assert m._target_type_key is resolution.target_type_key
    assert m._call_ids is resolution.call_ids
    assert "service" in m._NON_ADAPTER_KEYS and "service" in m._SKIP_CONN_KEYS
