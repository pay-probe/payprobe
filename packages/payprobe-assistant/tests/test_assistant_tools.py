"""REST-backed tool registry: dispatch, guardrails, journal, restore.

The ``backend`` fixture (an in-memory fake of the PayProbe REST surface) is
defined in conftest.py.
"""
from assistant_service import tools
from assistant_service.tools import ChangeJournal, ToolContext, dispatch, restore_journal


def _ctx(**kw):
    return ToolContext(journal=ChangeJournal(), **kw)


def test_tiers_split():
    read = {t.name for t in tools.tools_for(("read",))}
    write = {t.name for t in tools.tools_for(("write",))}
    assert "list_connections" in read and "upsert_connection" in write
    assert read.isdisjoint(write)


def test_unknown_tool(backend):
    out = dispatch(_ctx(), "frobnicate", {})
    assert out["ok"] is False and "unknown tool" in out["error"]


def test_list_and_get_environment(backend):
    assert "list_environments" in {t.name for t in tools.tools_for(("read",))}
    out = dispatch(_ctx(), "list_environments", {})
    assert out["ok"] and any(e["name"] == "mock" for e in out["result"])
    got = dispatch(_ctx(), "get_environment", {"name": "mock"})
    assert got["ok"] and got["result"]["name"] == "mock"
    missing = dispatch(_ctx(), "get_environment", {"name": "nope"})
    assert missing["ok"] is False


def test_upsert_connection_and_journal(backend):
    ctx = _ctx()
    out = dispatch(ctx, "upsert_connection",
                   {"name": "switch", "config": {"host": "h", "port": 5000}})
    assert out["ok"] and out["result"]["action"] == "created"
    assert "switch" in backend.connections
    assert ctx.journal.entries()[0]["resource"] == "connection"


def test_revert_upsert_then_delete(backend):
    ctx = _ctx()
    dispatch(ctx, "upsert_connection", {"name": "c", "config": {"port": 1}})
    assert restore_journal(ctx.journal.dump()) == 1
    assert "c" not in backend.connections  # created → removed on revert


def test_revert_delete_restores(backend):
    backend.connections["acq"] = {"host": "h", "port": 7000}
    ctx = _ctx()
    out = dispatch(ctx, "delete_connection", {"name": "acq"})
    assert out["ok"] and "acq" not in backend.connections
    restore_journal(ctx.journal.dump())
    assert backend.connections.get("acq", {}).get("port") == 7000


# -- secrets (ADR-0021 phase 0): the model sees a mask, the journal the value ----

def test_a_stored_secret_never_reaches_the_tool_result(backend):
    import json

    backend.connections["acq"] = {"host": "h", "api_key": "canary-key-7f3a91"}
    ctx = _ctx()
    for tool, args in (("get_connection", {"name": "acq"}), ("list_connections", {})):
        out = dispatch(ctx, tool, args)
        assert out["ok"] and "canary-key-7f3a91" not in json.dumps(out), tool


def test_the_journal_before_is_read_from_material_and_restores_the_secret(backend):
    backend.connections["acq"] = {"host": "h", "api_key": "canary-key-7f3a91"}
    ctx = _ctx()
    assert dispatch(ctx, "delete_connection", {"name": "acq"})["ok"]
    assert ctx.journal.dump()[0]["before"]["api_key"] == "canary-key-7f3a91"
    restore_journal(ctx.journal.dump())
    assert backend.connections["acq"]["api_key"] == "canary-key-7f3a91"


def test_an_edit_that_sends_the_mask_back_keeps_the_secret(backend):
    backend.connections["acq"] = {"host": "h", "api_key": "canary-key-7f3a91"}
    ctx = _ctx()
    config = dispatch(ctx, "get_connection", {"name": "acq"})["result"]
    config.pop("name")
    config["host"] = "h2"
    assert dispatch(ctx, "upsert_connection", {"name": "acq", "config": config})["ok"]
    assert backend.connections["acq"] == {"host": "h2", "api_key": "canary-key-7f3a91"}


def test_an_older_scenario_service_without_material_routes_still_journals(backend, monkeypatch):
    # a mixed-version upgrade: the peer answers the route-level 404, and its
    # ordinary route still returns the clear document
    from assistant_service import rest

    backend.connections["acq"] = {"host": "h", "port": 7000}

    def old_peer(method, url, body=None, raw=False):
        if "/material/" in url:
            raise RuntimeError(f'HTTP 404 {url}: {{"detail":"Not Found"}}')
        return backend(method, url, body, raw)

    monkeypatch.setattr(rest, "request", old_peer)
    ctx = _ctx()
    assert dispatch(ctx, "delete_connection", {"name": "acq"})["ok"]
    assert ctx.journal.dump()[0]["before"]["port"] == 7000  # not "did not exist"


def test_delete_connection_refused_while_the_index_names_a_scenario(backend):
    """ADR-0022: the guard asks the registry's index, one read, instead of
    downloading every scenario and searching its text."""
    backend.connections["sw"] = {"port": 1}
    backend.usage["sw"] = [{"id": "sc_1", "name": "Purchase", "how": ["pick"]},
                           {"id": "sc_2", "name": "Bare", "how": ["default"]}]
    ctx = _ctx()
    out = dispatch(ctx, "delete_connection", {"name": "sw"})
    assert out["ok"] is False and out["guardrail"] is True
    assert "2 scenario(s): 'Purchase', 'Bare' (as the default of its type)" in out["error"]
    assert "sw" in backend.connections and ctx.journal.records == []
    reads = [url for method, url in backend.seen if method == "GET"]
    assert reads[-1].endswith("/connections/sw/usage")
    assert not any("/scenarios" in url for url in reads)  # no scan of the scenarios


def test_the_revert_of_a_create_deletes_without_asking_the_usage(backend):
    """ADR-0022 item 24: the registry's delete route asks no usage because
    this revert goes through it. A scenario picked the connection after the
    assistant made it; the revert still removes it, in one DELETE."""
    ctx = _ctx()
    assert dispatch(ctx, "upsert_connection", {"name": "made", "config": {"port": 1}})["ok"]
    backend.usage["made"] = [{"id": "sc_1", "name": "Picks it", "how": ["pick"]}]
    assert dispatch(ctx, "delete_connection", {"name": "made"})["guardrail"] is True
    backend.seen.clear()
    assert restore_journal(ctx.journal.dump()) == 1
    assert "made" not in backend.connections
    assert [m for m, url in backend.seen if "/connections/made" in url] == ["DELETE"]


def test_delete_connection_refused_when_the_registry_cannot_say(backend, monkeypatch):
    """Fail closed: an older scenario-service without the usage route, or one
    that does not answer, leaves the connection where it is."""
    backend.connections["sw"] = {"port": 1}
    backend.usage_route = False
    out = dispatch(_ctx(), "delete_connection", {"name": "sw"})
    assert out["ok"] is False and out["guardrail"] is True
    assert "cannot check" in out["error"] and "sw" in backend.connections

    backend.usage_route = True

    def down(method, url, body=None, raw=False):
        if url.endswith("/usage"):
            raise RuntimeError(f"HTTP 0 {url}: connection error")
        return backend(method, url, body, raw)

    monkeypatch.setattr(tools.rest, "request", down)
    out = dispatch(_ctx(), "delete_connection", {"name": "sw"})
    assert out["ok"] is False and out["guardrail"] is True
    assert "connection error" in out["error"] and "sw" in backend.connections


def test_a_connection_name_goes_into_the_usage_url_as_one_segment(backend):
    backend.connections["a/b c"] = {"port": 1}
    usage = tools.RestBackend().connection_usage("a/b c")
    assert usage == {"connection": "a/b c", "scenarios": [], "total": 0}
    assert backend.seen[-1][1].endswith("/connections/a%2Fb%20c/usage")
    assert tools.RestBackend().connection_usage("ghost") is None  # a 404 is "no answer"


def test_delete_builtin_starter_flow_guardrail(backend):
    ctx = _ctx()
    out = dispatch(ctx, "delete_starter_flow", {"fid": "builtin_demo"})
    assert out["ok"] is False and out["guardrail"] is True


def test_set_variables_revert(backend):
    backend.variables = {"variables": {"a": "1"}, "secrets": []}
    ctx = _ctx()
    dispatch(ctx, "set_global_variables", {"variables": {"a": "2", "b": "3"}})
    assert backend.variables["variables"]["a"] == "2"
    restore_journal(ctx.journal.dump())
    assert backend.variables["variables"] == {"a": "1"}


def test_create_scenario_validates_and_reverts(backend):
    ctx = _ctx()
    good = {"name": "flow", "steps": [{"id": "s1", "target": "http",
                                       "action": "send_auth_request"}]}
    out = dispatch(ctx, "create_scenario", {"scenario": good})
    assert out["ok"]
    sid = out["result"]["id"]
    assert sid in backend.scenarios
    restore_journal(ctx.journal.dump())
    assert sid not in backend.scenarios


def test_create_scenario_rejects_invalid(backend):
    ctx = _ctx()
    bad = {"name": "bad", "steps": [{"id": "dup"}, {"id": "dup"}]}
    out = dispatch(ctx, "create_scenario", {"scenario": bad})
    assert out["ok"] is False and "invalid" in out["error"]
    assert backend.scenarios == {}


def test_the_text_search_of_scenarios_is_gone():
    """It read every scenario on every chat turn and missed a connection used
    as the default of its type (ADR-0022 defect 2)."""
    assert not hasattr(tools, "referenced_connection_names")
    import pytest

    with pytest.raises(TypeError):
        ToolContext(referenced_connections=set())


# -- service registry read tools (ADR-0022 Decision 22) ----------------------------


def test_list_services_passes_its_filters_to_the_registry(backend):
    backend.services["card-switch"] = {"name": "card-switch", "tier": "critical"}
    out = dispatch(_ctx(), "list_services", {"tier": "critical", "q": "card switch", "limit": 5})
    assert out["ok"] and out["result"]["services"][0]["name"] == "card-switch"
    # only the documented filters travel, encoded
    assert out["result"]["query"] == "tier=critical&q=card+switch"
    assert dispatch(_ctx(), "list_services", {})["result"]["query"] == ""


def test_get_service_adds_the_status_board_from_the_orchestrator(backend):
    backend.services["card-switch"] = {"name": "card-switch", "interfaces": [], "scenarios": []}
    backend.status_rows = [
        {"service": "card-switch", "environment": "uat", "run_id": "r1",
         "verdict": "failed", "finished_at": "2026-12-27T10:00:00+00:00"},
        {"service": "other", "environment": "uat", "run_id": "r2",
         "verdict": "passed", "finished_at": "2026-12-27T10:00:00+00:00"},
    ]
    out = dispatch(_ctx(), "get_service", {"name": "card-switch"})
    assert out["ok"], out
    assert [(r["environment"], r["verdict"]) for r in out["result"]["status"]] == [("uat", "failed")]
    urls = [url for _m, url in backend.seen]
    assert urls[-2] == f"{tools.rest.SCENARIO_API}/services/card-switch"
    assert urls[-1] == f"{tools.rest.RUN_API}/services/status?service=card-switch"

    missing = dispatch(_ctx(), "get_service", {"name": "ghost"})
    assert missing["ok"] is False and "no service 'ghost'" in missing["error"]


def test_get_service_still_answers_when_the_board_cannot_be_read(backend, monkeypatch):
    backend.services["card-switch"] = {"name": "card-switch"}

    def orchestrator_down(method, url, body=None, raw=False):
        if url.startswith(tools.rest.RUN_API):
            raise RuntimeError(f"HTTP 0 {url}: connection error")
        return backend(method, url, body, raw)

    monkeypatch.setattr(tools.rest, "request", orchestrator_down)
    out = dispatch(_ctx(), "get_service", {"name": "card-switch"})
    assert out["ok"] and out["result"]["status"] is None
    assert "could not be read" in out["result"]["status_note"]


def test_no_tool_writes_a_service():
    """ADR-0022 T5: a model reads the registry. A person writes it."""
    names = {t.name for t in tools.tools_for(("read", "write", "execute"))}
    assert {n for n in names if "service" in n} == {"list_services", "get_service"}
    assert {t.name for t in tools.tools_for(("write", "execute"))}.isdisjoint(
        {"list_services", "get_service"})


def _network_doc(flow_id="issuer-flow"):
    return {"name": "hsm net", "nodes": [
        {"id": "iss", "kind": "participant",
         "config": {"flow_id": flow_id, "instances": 2}}], "edges": []}


def test_network_tools_roundtrip_and_revert(backend):
    ctx = ToolContext()
    out = dispatch(ctx, "save_network",
                   {"network_id": "net-1", "network": _network_doc()})
    assert out["ok"] and out["result"]["action"] == "created"
    assert "net-1" in backend.network_flows

    rows = dispatch(ctx, "list_networks", {})["result"]
    assert rows[0]["id"] == "net-1" and rows[0]["nodes"] == {"participant": 1}

    plan = dispatch(ctx, "plan_network", {"network_id": "net-1"})["result"]
    assert plan["participants"][0]["flow_id"] == "issuer-flow"

    dispatch(ctx, "delete_network", {"network_id": "net-1"})
    assert "net-1" not in backend.network_flows

    # revert newest-first: delete undone (restored), then create undone (gone)
    restore_journal(ctx.journal.dump())
    assert "net-1" not in backend.network_flows


def test_save_network_rejects_dangling_reference(backend):
    ctx = ToolContext()
    out = dispatch(ctx, "save_network",
                   {"network_id": "bad", "network": _network_doc("ghost")})
    assert out["ok"] is False and "ghost" in out["error"]
    assert "bad" not in backend.network_flows
    assert ctx.journal.entries() == []           # nothing journalled


def test_get_network_not_found(backend):
    out = dispatch(ToolContext(), "get_network", {"network_id": "nope"})
    assert out["ok"] is False and out["guardrail"] is False


def test_runtime_read_tools(backend):
    ctx = ToolContext()
    assert dispatch(ctx, "platform_status", {})["result"]["status"] == "ok"
    assert dispatch(ctx, "list_runs", {})["result"][0]["id"] == "run-1"
    runs = dispatch(ctx, "list_network_runs", {})["result"]
    assert runs[0]["health"]["ready"] is True
    assert dispatch(ctx, "list_running_participants", {})["result"][0]["port"] == 8201
    assert dispatch(ctx, "list_running_simulators", {})["result"][0]["id"] == "hsm-8000"
    assert dispatch(ctx, "list_load_runs", {"limit": 1})["result"][0]["tps"] == 1200
    # runtime tools are read-tier: available in advisor mode, never journalled
    assert ctx.journal.entries() == []
    read_names = {t.name for t in tools.tools_for(("read",))}
    assert {"platform_status", "list_runs", "list_network_runs",
            "list_running_participants", "list_running_simulators",
            "list_load_runs"} <= read_names
