"""The orchestrator and registry secrets (ADR-0021 phase 0 item 1).

scenario-service returns connections, environments and NATS servers masked.
The orchestrator runs the adapters, so it reads the clear documents from the
service-only `/material/...` routes, through the one function every registry
read uses. It never hands a clear document, nor a mask, to anyone else.

Every secret here is a made-up canary string.
"""
import json
import logging
import os

os.environ["DISABLE_SCHEDULER"] = "1"

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from orchestrator.api import main as m  # noqa: E402
from payprobe_common.crypto import MASK_PREFIX, mask_value  # noqa: E402

CANARY = "canary-api-key-7f3a91"
#: a signed-in user, the only kind of caller a mask is resolved for
_USER = {"sub": "olga", "roles": ["operator"]}
BASE = "http://scenario.test:8000"


@pytest.fixture(autouse=True)
def _scenario_url(monkeypatch):
    monkeypatch.setattr(m, "SCENARIO_API_URL", BASE)


# -- which reads go to the material routes ---------------------------------------


@pytest.mark.parametrize("url,expected", [
    (f"{BASE}/connections", f"{BASE}/material/connections"),
    (f"{BASE}/connections/acq", f"{BASE}/material/connections/acq"),
    (f"{BASE}/environments", f"{BASE}/material/environments"),
    (f"{BASE}/environments/uat%20x", f"{BASE}/material/environments/uat%20x"),
    (f"{BASE}/nats-servers/main", f"{BASE}/material/nats-servers/main"),
    # everything else is read where it always was
    (f"{BASE}/scenarios/s1", f"{BASE}/scenarios/s1"),
    (f"{BASE}/participant-flows/issuer", f"{BASE}/participant-flows/issuer"),
    (f"{BASE}/connections-extra", f"{BASE}/connections-extra"),
    ("http://agent-hub:8600/connections", "http://agent-hub:8600/connections"),
])
def test_material_url(url, expected):
    assert m._material_url(url) == expected


def _client_factory(monkeypatch, handler):
    """Make `_http_get_json` talk to `handler` instead of the network."""
    real = httpx.AsyncClient
    seen: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(_handler), **kw))
    return seen


async def test_a_registry_read_asks_the_material_route(monkeypatch):
    seen = _client_factory(monkeypatch, lambda r: httpx.Response(200, json={"api_key": CANARY}))
    doc = await m._http_get_json(f"{BASE}/connections/acq")
    assert doc == {"api_key": CANARY}
    assert [str(r.url) for r in seen] == [f"{BASE}/material/connections/acq"]


@pytest.mark.parametrize("status", [401, 403])
async def test_a_refused_material_read_is_loud(monkeypatch, caplog, status):
    _client_factory(monkeypatch, lambda r: httpx.Response(status, json={"detail": "no"}))
    with caplog.at_level(logging.ERROR, logger="orchestrator"):
        with pytest.raises(m.RegistryAccessRefused):
            await m._http_get_json(f"{BASE}/environments/uat")
    assert any("refused the orchestrator" in r.getMessage() for r in caplog.records)


async def test_an_older_scenario_service_is_read_on_its_old_route(monkeypatch, caplog):
    def handler(request):
        if "/material/" in str(request.url):
            return httpx.Response(404, json={"detail": "Not Found"})  # no such route
        return httpx.Response(200, json={"api_key": CANARY})

    seen = _client_factory(monkeypatch, handler)
    with caplog.at_level(logging.WARNING, logger="orchestrator"):
        doc = await m._http_get_json(f"{BASE}/connections/acq")
    assert doc == {"api_key": CANARY}
    assert [str(r.url) for r in seen] == [f"{BASE}/material/connections/acq",
                                          f"{BASE}/connections/acq"]
    assert any("older version" in r.getMessage() for r in caplog.records)


async def test_a_missing_record_is_still_a_404(monkeypatch):
    seen = _client_factory(
        monkeypatch, lambda r: httpx.Response(404, json={"detail": "no connection 'x'"}))
    with pytest.raises(httpx.HTTPStatusError):
        await m._http_get_json(f"{BASE}/connections/x")
    assert len(seen) == 1  # no second try on the masked route


# -- a refused read never falls back to another environment -----------------------


async def test_a_refused_environment_read_does_not_fall_back_to_a_bundled_file(monkeypatch):
    async def refused(url):
        raise m.RegistryAccessRefused("scenario-service refused (HTTP 403)")

    monkeypatch.setattr(m, "_http_get_json", refused)
    monkeypatch.setattr(m, "_load_env_file", lambda name: {"name": "bundled", "adapters": {}})
    with pytest.raises(HTTPException) as exc:
        await m._load_env_by_name("mock")
    assert exc.value.status_code == 502

    async def unreachable(url):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(m, "_http_get_json", unreachable)
    assert (await m._load_env_by_name("mock"))["name"] == "bundled"  # as before


# -- what the orchestrator hands back ----------------------------------------------


async def test_the_environment_route_masks_and_a_run_still_gets_the_value(monkeypatch):
    async def fake(url):
        assert url.endswith("/environments/uat")
        return {"key": "uat", "name": "UAT",
                "adapters": {"acq": {"adapter": "http", "api_key": CANARY,
                                     "client_secret": "${secret.acq}"}}}

    monkeypatch.setattr(m, "_http_get_json", fake)
    shown = await m.get_environment("uat")
    assert CANARY not in json.dumps(shown)
    assert shown["adapters"]["acq"]["api_key"] == mask_value(CANARY)
    assert shown["adapters"]["acq"]["client_secret"] == "${secret.acq}"
    # the run path reads the same record and keeps the usable credential
    assert (await m._load_env_by_name("uat"))["adapters"]["acq"]["api_key"] == CANARY


# -- Test on a connection whose form still holds masks ------------------------------


async def test_connection_test_resolves_a_mask_from_the_stored_secret(monkeypatch):
    built: dict = {}

    class _Probe:
        def __init__(self, cfg):
            built.update(cfg)

        async def connect(self):
            pass

        async def health_check(self):
            return True

        async def disconnect(self):
            pass

    async def fake(url):
        assert url.endswith("/connections")
        return [{"name": "acq", "adapter": "http", "api_key": CANARY}]

    from worker.adapters import registry

    monkeypatch.setattr(m, "_http_get_json", fake)
    monkeypatch.setitem(registry.ADAPTER_MAP, "http", _Probe)
    out = await m.test_connection(caller=_USER, req=m.TestConnectionRequest(
        config={"adapter": "http", "base_url": "http://acq.test", "api_key": mask_value(CANARY)}))
    assert out["ok"] is True, out
    assert built["api_key"] == CANARY  # the adapter got the real value, not the mask


async def test_connection_test_refuses_a_mask_with_nothing_behind_it(monkeypatch):
    async def fake(url):
        return []

    monkeypatch.setattr(m, "_http_get_json", fake)
    out = await m.test_connection(caller=_USER, req=m.TestConnectionRequest(
        config={"adapter": "http", "base_url": "http://acq.test",
                "api_key": MASK_PREFIX + "deadbeef"}))
    assert out["ok"] is False
    assert "api_key" in out["error"] and "masked" in out["error"]


# -- the proof: a canary sweep over the orchestrator's GET routes -------------------


def _routes(router, prefix: str = ""):
    for route in router.routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _routes(inner, prefix + (getattr(inner, "prefix", "") or ""))
        elif hasattr(route, "path"):
            full = route.path if route.path.startswith(prefix) else prefix + route.path
            yield full, (getattr(route, "methods", None) or set())


async def test_no_orchestrator_get_route_returns_a_registry_secret(monkeypatch):
    """Every GET route that can be called without a run id, with a registry
    whose every record carries the canary. The orchestrator reads the clear
    documents; none of its answers may quote the secret."""
    record = {"name": "acq", "key": "acq", "adapter": "http", "base_url": "http://127.0.0.1:1",
              "host": "127.0.0.1", "port": 1, "api_key": CANARY,
              "auth": {"password": CANARY, "token": CANARY},
              "servers": ["nats://127.0.0.1:1"], "adapters": {"acq": {"api_key": CANARY}},
              "environment_overrides": {"uat": {"api_key": CANARY}}}

    async def fake(url):
        path = url.replace(BASE, "").split("?")[0].strip("/")
        kind, _, name = path.partition("/")
        if kind in ("connections", "environments", "nats-servers"):
            return dict(record) if name else [dict(record)]
        raise httpx.ConnectError("not part of this test")

    monkeypatch.setattr(m, "_http_get_json", fake)
    # something running too: a simulator and a participant built from a clear
    # configuration, as the orchestrator builds them from the material routes
    from worker.adapters.tcp.responder import TcpResponder

    running = {"host": "127.0.0.1", "port": 0, "protocol": "iso8583", "api_key": CANARY,
               "auth": {"password": CANARY}, "mac": {"key": CANARY}, "rules": []}
    sim = TcpResponder(dict(running))
    sim._label = "sim"
    sim.received.append({"mti": "0200", "headers": {"authorization": CANARY}})
    monkeypatch.setitem(m.SIMULATORS, "sim1", sim)
    monkeypatch.setitem(m.PARTICIPANTS, "p1", TcpResponder(dict(running)))
    fills = {"{name}": "acq", "{connection}": "acq", "{server}": "acq",
             "{sid}": "sim1", "{pid}": "p1"}
    paths = []
    for path, methods in _routes(m.app):
        if "GET" not in methods:
            continue
        for token, value in fills.items():
            path = path.replace(token, value)
        if "{" not in path:
            paths.append(path)
    assert "/environments/acq" in paths and "/environments" in paths
    # the broker pages read a connection or a server by name and may quote it
    paths += ["/kafka/cluster?connection=acq", "/kafka/topics?connection=acq",
              "/kafka/groups?connection=acq", "/nats/cluster?server=acq"]

    transport = httpx.ASGITransport(app=m.app, raise_app_exceptions=False)
    leaks, served, statuses = [], 0, {}
    async with httpx.AsyncClient(transport=transport, base_url="http://orch.test",
                                 timeout=20) as client:
        for path in paths:
            if path in ("/events", "/metrics") or "stream" in path or path.startswith("/ws"):
                continue  # endless streams and the exposition format
            try:
                r = await client.get(path)
            except httpx.HTTPError:
                continue
            served += r.status_code == 200
            statuses[path] = r.status_code
            if CANARY in r.text:
                leaks.append(path)
    assert statuses.get("/simulators/sim1") == 200 and statuses.get("/participants/p1") == 200
    assert served > 15, served
    assert not leaks, leaks


# -- Test connection never answers with a secret it resolved (review, 2026-12-26) ----


async def test_connection_test_never_echoes_a_resolved_secret(monkeypatch):
    """An adapter quotes its configuration when it fails (a creds path that
    does not open, a DSN that does not parse). A caller who sent a mask does
    not know the value, so the answer must not be the place to read it."""

    class _Echo:
        def __init__(self, cfg):
            self.cfg = cfg
            self.last_health = {"detail": f"signed on with {cfg['api_key']}"}

        def wire_events(self):
            key = self.cfg["api_key"].encode().hex()
            return [{"dir": "tx", "hex": b"LOGIN ".hex() + key}, {"dir": "tx", "hex": key[:24]}]

        async def connect(self):
            raise OSError(f"cannot open credentials '{self.cfg['api_key']}'")

        async def health_check(self):
            return False

        async def disconnect(self):
            pass

    async def fake(url):
        return [{"name": "acq", "adapter": "http", "api_key": CANARY}]

    from worker.adapters import registry

    monkeypatch.setattr(m, "_http_get_json", fake)
    monkeypatch.setitem(registry.ADAPTER_MAP, "http", _Echo)
    out = await m.test_connection(caller=_USER, req=m.TestConnectionRequest(
        config={"adapter": "http", "base_url": "http://acq.test", "api_key": mask_value(CANARY)}))
    text = json.dumps(out)
    assert out["ok"] is False
    assert CANARY not in text
    assert mask_value(CANARY) in out["error"]  # the reader still sees which value it was

    scrubbed = m._scrub_secrets(
        {"error": f"x {CANARY}", "wire": [{"hex": ("AB" + CANARY).encode().hex().upper()},
                                          {"hex": "00" + CANARY.encode().hex()[:20]}],
         "n": 5}, {CANARY})
    assert CANARY not in json.dumps(scrubbed) and scrubbed["n"] == 5
    for row in scrubbed["wire"]:
        assert CANARY.encode().hex()[:16] not in row["hex"].lower()


async def test_connection_test_leaves_a_typed_secret_alone(monkeypatch):
    # the caller typed it: nothing was resolved, nothing is scrubbed
    class _Echo:
        def __init__(self, cfg):
            self.cfg = cfg

        async def connect(self):
            raise OSError(f"refused for key {self.cfg['api_key']}")

        async def health_check(self):
            return False

        async def disconnect(self):
            pass

    from worker.adapters import registry

    monkeypatch.setitem(registry.ADAPTER_MAP, "http", _Echo)
    out = await m.test_connection(caller=_USER, req=m.TestConnectionRequest(
        config={"adapter": "http", "base_url": "http://acq.test", "api_key": "typed-by-hand"}))
    assert "typed-by-hand" in out["error"]


# -- a mask is resolved for a person, not for a service or an agent (decision 1b) ----


@pytest.mark.parametrize("caller,resolved", [
    ({"sub": "olga", "roles": ["viewer"]}, True),            # any signed-in user
    ({"dev": True}, True),                                    # a dev stack without auth
    ({"static": True}, True),                                 # API_TOKEN mode cannot tell callers apart
    ({"sub": "mcp-server", "svc": "mcp-server"}, False),      # the MCP server
    ({"sub": "agent-hub", "svc": "agent-hub"}, False),
    ({"sub": "olga", "roles": ["admin"], "act": {"agent": "config"}}, False),  # an agent
    (None, False),                                            # no verified claims at all
], ids=["user", "dev", "static", "svc-mcp", "svc-agent-hub", "on-behalf-of", "no-claims"])
async def test_connection_test_resolves_a_mask_only_for_a_person(monkeypatch, caller, resolved):
    """A model that can call Test could otherwise name its own host and have
    a stored secret sent there."""
    built: dict = {}

    class _Probe:
        def __init__(self, cfg):
            built.update(cfg)

        async def connect(self):
            pass

        async def health_check(self):
            return True

        async def disconnect(self):
            pass

    async def fake(url):
        return [{"name": "acq", "adapter": "http", "api_key": CANARY}]

    from worker.adapters import registry

    monkeypatch.setattr(m, "_http_get_json", fake)
    monkeypatch.setitem(registry.ADAPTER_MAP, "http", _Probe)
    req = m.TestConnectionRequest(
        config={"adapter": "http", "base_url": "http://attacker.test", "api_key": mask_value(CANARY)})
    out = await (m.test_connection(req) if caller is None else m.test_connection(req, caller=caller))
    if resolved:
        assert out["ok"] is True and built["api_key"] == CANARY
    else:
        assert out["ok"] is False and built == {}, "no adapter is built, nothing is sent"
        assert "signed-in user" in out["error"] and CANARY not in json.dumps(out)


async def test_connection_test_without_a_mask_is_open_to_a_service(monkeypatch):
    # the MCP tool still tests a configuration it was given whole
    class _Probe:
        def __init__(self, cfg):
            pass

        async def connect(self):
            pass

        async def health_check(self):
            return True

        async def disconnect(self):
            pass

    from worker.adapters import registry

    monkeypatch.setitem(registry.ADAPTER_MAP, "http", _Probe)
    out = await m.test_connection(
        m.TestConnectionRequest(config={"adapter": "http", "base_url": "http://x.test",
                                        "api_key": "typed"}),
        caller={"sub": "mcp-server", "svc": "mcp-server"})
    assert out["ok"] is True
