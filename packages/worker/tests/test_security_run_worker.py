"""A security run inside the worker (ADR-0021 phase 1 items 6 to 8).

The engine takes the signed scope from the run's environment. From then on
every socket the run opens is checked against it in the worker, whatever the
orchestrator checked before: these tests never call the orchestrator.
"""

import asyncio
import ssl
import time

import pytest

from payprobe_common import security_scope as ss
from payprobe_common.security_scope import ScopeError
from worker.adapters.http.adapter import HttpAdapter
from worker.adapters.registry import AdapterRegistry
from worker.adapters.tcp.adapter import TcpAdapter
from worker.adapters.tcp.responder import TcpResponder
from worker.engine.engine import WorkerEngine
from worker.engine.events import InMemorySink
from worker.engine.http_runner import run_http

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web

TEST_BIN = {"name": "test-visa", "bin": "400000", "length": 16}
TEST_PAN = "4000001234567899"
OTHER_PAN = "5555555555554444"


def signed_scope(targets, **over):
    doc = {
        "v": 1,
        "run_id": "run-1",
        "record_id": "rec-1",
        "record_hash": "h" * 64,
        "targets": targets,
        "techniques": [],
        "test_card_ranges": [TEST_BIN],
        "limits": {"max_rps": 50, "max_requests": 100, "max_duration_s": 60},
        "not_after": time.time() + 3600,
        "starter": "alice",
        "approver": "bob",
        "loopback_only": False,
    }
    doc.update(over)
    return ss.sign_scope(doc)


def tcp_target(port, host="127.0.0.1", addresses=("127.0.0.1",)):
    return {"scheme": "tcp", "host": host, "port": port, "addresses": list(addresses)}


def http_target(port, host="127.0.0.1", addresses=("127.0.0.1",), scheme="http"):
    return {"scheme": scheme, "host": host, "port": port, "addresses": list(addresses)}


def tcp_cfg(port, host="127.0.0.1", **over):
    cfg = {
        "adapter": "tcp",
        "host": host,
        "port": port,
        "sign_on": {"enabled": False},
        "reconnect": {"enabled": False},
        "response_timeout_sec": 2,
        "connect_timeout_sec": 2,
    }
    cfg.update(over)
    return cfg


@pytest.fixture
def dns(monkeypatch):
    table: dict[str, list[str]] = {}

    async def resolve(host: str, port: int) -> list[str]:
        if host not in table:
            raise OSError(f"no such host {host}")
        return list(table[host])

    monkeypatch.setattr(ss, "RESOLVER", resolve)
    return table


@pytest.fixture
async def switch():
    """Two ISO 8583 listeners on loopback: the approved one and another."""
    approved = TcpResponder(
        {"protocol": "iso8583", "default": {"echo": ["11", "37"], "set": {"39": "00"}}}
    )
    other = TcpResponder(
        {"protocol": "iso8583", "default": {"echo": ["11", "37"], "set": {"39": "00"}}}
    )
    ports = (await approved.start(), await other.start())
    yield approved, other, ports
    await approved.stop()
    await other.stop()


def sent(responder) -> list[dict]:
    """What a run sent to a listener: the 0800 echo of a health check is not
    a request of the run."""
    return [m for m in responder.received if m.get("mti") != "0800"]


class Site:
    """A small HTTP site on loopback that counts what reaches it."""

    def __init__(self) -> None:
        self.hits: list[dict] = []
        self.port = 0
        self._runner = None

    async def start(self, ssl_context=None) -> int:
        app = web.Application()
        app.router.add_route("*", "/ok", self._ok)
        app.router.add_route("*", "/token", self._token)
        app.router.add_route("*", "/away", self._away)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0, ssl_context=ssl_context)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    async def _ok(self, request):
        self.hits.append({"path": request.path, "host": request.headers.get("Host")})
        return web.json_response({"ok": True, "host": request.headers.get("Host")})

    async def _token(self, request):
        self.hits.append({"path": request.path, "host": request.headers.get("Host")})
        return web.json_response({"access_token": "tok-1", "expires_in": 300})

    async def _away(self, request):
        self.hits.append({"path": request.path, "host": request.headers.get("Host")})
        raise web.HTTPFound(location=request.query.get("to", "/ok"))


@pytest.fixture
async def sites():
    approved, other = Site(), Site()
    await approved.start()
    await other.start()
    yield approved, other
    await approved.stop()
    await other.stop()


# -- the registry binds the scope to what it builds -----------------------------


async def test_a_scoped_registry_connects_to_a_target_on_the_record(switch):
    approved, _other, (port, _) = switch
    env = {"adapters": {"sw": tcp_cfg(port)}, ss.ENV_KEY: signed_scope([tcp_target(port)])}
    registry = AdapterRegistry(env)
    adapter = await registry.get("sw")
    try:
        assert adapter.security_scope is registry.security_scope
        res = await adapter.execute("send_0200", {"amount": 1000, "pan": TEST_PAN})
        assert res.success, res.error
        assert len(approved.received) == 1
    finally:
        await registry.disconnect_all()


async def test_a_target_that_is_not_on_the_record_is_never_dialled(switch):
    _approved, other, (port, other_port) = switch
    env = {
        "adapters": {"sw": tcp_cfg(other_port)},
        ss.ENV_KEY: signed_scope([tcp_target(port)]),
    }
    registry = AdapterRegistry(env)
    with pytest.raises(ScopeError) as exc:
        await registry.get("sw")
    assert exc.value.reason == "out_of_scope"
    await asyncio.sleep(0.05)
    assert other._conns == set() and other.received == []


async def test_a_refused_target_is_not_dialled_again_by_the_health_retry(switch):
    _approved, other, (port, other_port) = switch
    env = {
        "adapters": {"sw": tcp_cfg(other_port)},
        ss.ENV_KEY: signed_scope([tcp_target(port)]),
    }
    registry = AdapterRegistry(env)
    await registry.warmup(["sw"])
    assert "out_of_scope" in registry._warmup_errors["sw"]
    assert await registry.retry_unhealthy({"sw"}) == {"sw": False}
    assert (await registry.health_check_all())["sw"] is False
    assert other._conns == set()


async def test_a_name_is_dialled_at_the_address_the_record_was_approved_with(switch, dns):
    approved, _other, (port, _other_port) = switch
    # the name now resolves to two addresses: only the approved one is used
    dns["switch.test"] = ["127.0.0.2", "127.0.0.1"]
    env = {
        "adapters": {"sw": tcp_cfg(port, host="switch.test")},
        ss.ENV_KEY: signed_scope([tcp_target(port, host="switch.test")]),
    }
    registry = AdapterRegistry(env)
    adapter = await registry.get("sw")
    try:
        res = await adapter.execute("send_0200", {"amount": 1000, "pan": TEST_PAN})
        assert res.success, res.error
        assert len(approved.received) == 1
    finally:
        await registry.disconnect_all()


async def test_a_name_that_resolves_elsewhere_after_approval_is_never_dialled(switch, dns):
    approved, _other, (port, _other_port) = switch
    # approved with 10.0.0.5; today the name points at the loopback listener
    dns["switch.test"] = ["127.0.0.1"]
    env = {
        "adapters": {"sw": tcp_cfg(port, host="switch.test")},
        ss.ENV_KEY: signed_scope([tcp_target(port, host="switch.test", addresses=["10.0.0.5"])]),
    }
    registry = AdapterRegistry(env)
    with pytest.raises(ScopeError) as exc:
        await registry.get("sw")
    assert exc.value.reason == "dns_changed"
    await asyncio.sleep(0.05)
    assert approved._conns == set()


@pytest.mark.parametrize(
    "config",
    [
        {"adapter": "kafka", "bootstrap_servers": "127.0.0.1:9092"},
        {"adapter": "nats", "host": "127.0.0.1", "port": 4222},
        {"adapter": "grpc", "target": "127.0.0.1:50051"},
        {"adapter": "db_probe_core", "host": "127.0.0.1", "port": 5432},
        {"adapter": "mcp", "base_url": "http://127.0.0.1:9/mcp"},
        {"adapter": "insight", "base_url": "http://127.0.0.1:9"},
        {"adapter": "payshield", "host": "127.0.0.1", "port": 1500},
        {"adapter": "mock"},
        {"adapter": "tcp", "host": "127.0.0.1", "port": 1, "mock": True},
    ],
)
async def test_a_scoped_registry_builds_only_tcp_and_http_adapters(config):
    env = {"adapters": {"x": config}, ss.ENV_KEY: signed_scope([tcp_target(1)])}
    registry = AdapterRegistry(env)
    with pytest.raises(ScopeError) as exc:
        await registry.get("x")
    assert exc.value.reason == "not_allowed"


async def test_mock_mode_is_refused_inside_a_security_run():
    env = {
        "mode": "mock",
        "adapters": {"x": {"adapter": "tcp", "host": "127.0.0.1", "port": 1}},
        ss.ENV_KEY: signed_scope([tcp_target(1)]),
    }
    with pytest.raises(ScopeError) as exc:
        await AdapterRegistry(env).get("x")
    assert exc.value.reason == "not_allowed"


async def test_group_members_carry_the_scope_and_other_kinds_are_refused(switch):
    approved, other, (port, other_port) = switch
    env = {
        "adapters": {
            "grp": {
                "adapter": "group",
                "members": [
                    {"name": "a", "config": tcp_cfg(port)},
                    {"name": "b", "config": tcp_cfg(other_port)},
                ],
            },
            "bad": {
                "adapter": "group",
                "members": [{"name": "k", "config": {"adapter": "kafka"}}],
            },
        },
        ss.ENV_KEY: signed_scope([tcp_target(port)]),
    }
    registry = AdapterRegistry(env)
    try:
        group = await registry.get("grp")
        ok, refused = 0, []
        for _ in range(4):
            try:
                res = await group.execute("send_0200", {"pan": TEST_PAN})
                ok += bool(res.success)
            except ScopeError as exc:
                refused.append(exc.reason)
        # the member on the record answers; the other member is never dialled
        assert ok >= 1 and refused and set(refused) == {"out_of_scope"}
        assert other._conns == set() and other.received == []
        assert len(approved.received) >= 1
        with pytest.raises(ScopeError):
            bad = await registry.get("bad")
            await bad.execute("send", {})
    finally:
        await registry.disconnect_all()


async def test_a_scope_that_does_not_verify_refuses_every_connect(switch, monkeypatch):
    """A load worker or a flow host without the orchestrator's key."""
    approved, _other, (port, _) = switch
    scope = signed_scope([tcp_target(port)])
    monkeypatch.setattr(ss, "_PROCESS_KEY", b"another process" * 3)
    env = {"adapters": {"sw": tcp_cfg(port)}, ss.ENV_KEY: scope}
    engine = WorkerEngine(env)
    with pytest.raises(ScopeError) as exc:
        await engine._execute_step("sw", "send_0200", {"pan": TEST_PAN}, [])
    assert exc.value.reason == "bad_signature"
    await asyncio.sleep(0.05)
    assert approved._conns == set()


# -- reconnect ----------------------------------------------------------------


async def test_a_refusal_ends_the_reconnect_loop(switch):
    approved, _other, (port, _) = switch
    env = {
        "adapters": {
            "sw": tcp_cfg(
                port,
                reconnect={"enabled": True, "backoff_initial_sec": 0.01, "backoff_max_sec": 0.02},
            )
        },
        ss.ENV_KEY: signed_scope([tcp_target(port)]),
    }
    registry = AdapterRegistry(env)
    adapter = await registry.get("sw")
    try:
        # the run is stopped, then the peer drops the connection
        registry.security_scope.trip("stopped", "stop-all")
        await asyncio.sleep(0.05)
        assert approved._conns
        for writer in list(approved._conns):
            writer.close()
        for _ in range(100):
            await asyncio.sleep(0.01)
            if adapter._reconnect_task is not None and adapter._reconnect_task.done():
                break
        assert adapter._reconnect_task is not None and adapter._reconnect_task.done()
        await asyncio.sleep(0.1)
        assert approved._conns == set()  # nobody came back
    finally:
        await registry.disconnect_all()


# -- limits and test cards ------------------------------------------------------


async def test_a_card_outside_the_test_ranges_is_not_sent_and_stops_the_run(switch):
    approved, _other, (port, _) = switch
    env = {"adapters": {"sw": tcp_cfg(port)}, ss.ENV_KEY: signed_scope([tcp_target(port)])}
    engine = WorkerEngine(env)
    try:
        with pytest.raises(ScopeError) as exc:
            await engine._execute_step("sw", "send_0200", {"amount": 1, "pan": OTHER_PAN}, [])
        assert exc.value.reason == "card_out_of_range"
        assert OTHER_PAN not in str(exc.value)
        assert approved.received == []
        # the run is stopped: a good card is not sent either
        with pytest.raises(ScopeError) as exc:
            await engine._execute_step("sw", "send_0200", {"amount": 1, "pan": TEST_PAN}, [])
        assert exc.value.reason == "card_out_of_range"
        assert approved.received == []
    finally:
        await engine.teardown()


async def test_the_request_limit_is_enforced_in_the_worker(switch):
    approved, _other, (port, _) = switch
    scope = signed_scope(
        [tcp_target(port)], limits={"max_rps": 50, "max_requests": 2, "max_duration_s": 60}
    )
    engine = WorkerEngine({"adapters": {"sw": tcp_cfg(port)}, ss.ENV_KEY: scope})
    try:
        for _ in range(2):
            res = await engine._execute_step("sw", "send_0200", {"pan": TEST_PAN}, [])
            assert res.success
        with pytest.raises(ScopeError) as exc:
            await engine._execute_step("sw", "send_0200", {"pan": TEST_PAN}, [])
        assert exc.value.reason == "limit"
        assert len(approved.received) == 2
    finally:
        await engine.teardown()


# -- http -----------------------------------------------------------------------


async def test_http_inside_the_scope_is_sent(sites):
    approved, _other = sites
    scope = ss.verify_scope(signed_scope([http_target(approved.port)]))
    res = await run_http(
        {"method": "GET", "url": f"http://127.0.0.1:{approved.port}/ok"}, {}, scope
    )
    assert res.ok, res.error
    assert len(approved.hits) == 1


async def test_http_to_a_host_or_port_outside_the_scope_is_never_sent(sites):
    approved, other = sites
    scope = ss.verify_scope(signed_scope([http_target(approved.port)]))
    res = await run_http({"method": "GET", "url": f"http://127.0.0.1:{other.port}/ok"}, {}, scope)
    assert not res.ok and "out_of_scope" in res.error
    res = await run_http(
        {"method": "GET", "url": f"http://localhost:{approved.port}/ok"}, {}, scope
    )
    assert not res.ok and "out_of_scope" in res.error
    assert other.hits == [] and approved.hits == []


async def test_a_redirect_is_the_answer_and_is_never_followed(sites):
    approved, other = sites
    scope = ss.verify_scope(signed_scope([http_target(approved.port)]))
    cfg = {
        "method": "GET",
        "url": f"http://127.0.0.1:{approved.port}/away?to=http://127.0.0.1:{other.port}/ok",
        "options": {"followRedirects": True},
    }
    res = await run_http(cfg, {}, scope)
    assert res.status_code == 302
    assert other.hits == []
    # the same request outside a security run follows the redirect, as before
    res = await run_http(cfg, {})
    assert res.status_code == 200 and len(other.hits) == 1


async def test_an_http_name_is_pinned_and_the_host_header_keeps_the_name(sites, dns):
    approved, _other = sites
    dns["api.test"] = ["127.0.0.2", "127.0.0.1"]
    scope = ss.verify_scope(signed_scope([http_target(approved.port, host="api.test")]))
    res = await run_http({"method": "GET", "url": f"http://api.test:{approved.port}/ok"}, {}, scope)
    assert res.ok, res.error
    assert approved.hits[0]["host"] == f"api.test:{approved.port}"


async def test_an_http_name_that_resolves_elsewhere_after_approval_is_never_sent(sites, dns):
    approved, _other = sites
    dns["api.test"] = ["127.0.0.1"]
    scope = ss.verify_scope(
        signed_scope([http_target(approved.port, host="api.test", addresses=["10.0.0.6"])])
    )
    res = await run_http({"method": "GET", "url": f"http://api.test:{approved.port}/ok"}, {}, scope)
    assert not res.ok and "dns_changed" in res.error
    assert approved.hits == []


async def test_proxy_settings_of_the_process_are_ignored_inside_a_security_run(sites, monkeypatch):
    approved, other = sites
    # a proxy that would receive the request if the client trusted the environment
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{other.port}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    scope = ss.verify_scope(signed_scope([http_target(approved.port)]))
    res = await run_http(
        {"method": "GET", "url": f"http://127.0.0.1:{approved.port}/ok"}, {}, scope
    )
    assert res.ok, res.error
    assert len(approved.hits) == 1 and other.hits == []


async def test_an_http_request_without_a_scope_inside_a_security_run_is_refused(sites):
    approved, _other = sites
    scope = ss.verify_scope(signed_scope([http_target(approved.port)]))
    with ss.active(scope):
        res = await run_http({"method": "GET", "url": f"http://127.0.0.1:{approved.port}/ok"}, {})
    assert not res.ok and "scope_required" in res.error
    assert approved.hits == []


async def test_a_card_outside_the_ranges_in_an_http_body_or_url_is_not_sent(sites):
    approved, _other = sites
    scope = ss.verify_scope(signed_scope([http_target(approved.port)]))
    cfg = {
        "method": "POST",
        "url": f"http://127.0.0.1:{approved.port}/ok",
        "sendBody": True,
        "body": {"card": {"number": OTHER_PAN}},
    }
    res = await run_http(cfg, {}, scope)
    assert not res.ok and "card_out_of_range" in res.error and OTHER_PAN not in res.error
    assert approved.hits == []
    scope = ss.verify_scope(signed_scope([http_target(approved.port)]))
    res = await run_http(
        {"method": "GET", "url": f"http://127.0.0.1:{approved.port}/ok?pan={OTHER_PAN}"}, {}, scope
    )
    assert not res.ok and "card_out_of_range" in res.error
    assert approved.hits == []


async def test_the_oauth_token_request_is_checked_like_any_other(sites):
    from worker.engine.http_runner import clear_oauth_token_cache

    clear_oauth_token_cache()
    approved, other = sites
    scope = ss.verify_scope(signed_scope([http_target(approved.port)]))
    cfg = {
        "method": "GET",
        "url": f"http://127.0.0.1:{approved.port}/ok",
        "authentication": {
            "type": "oauth2_client_credentials",
            "token_url": f"http://127.0.0.1:{other.port}/token",
            "client_id": "id",
            "client_secret": "s",
        },
    }
    res = await run_http(cfg, {}, scope)
    assert not res.ok and "out_of_scope" in res.error
    assert other.hits == [] and approved.hits == []
    # a token cached by an ordinary run is not reused: the token host is dialled
    # and checked again
    plain = await run_http(cfg, {})
    assert plain.ok and len(other.hits) == 1
    res = await run_http(cfg, {}, scope)
    assert not res.ok and "out_of_scope" in res.error
    clear_oauth_token_cache()


async def test_the_http_adapter_passes_its_scope_on_execute_and_on_health(sites):
    approved, other = sites
    scope_doc = signed_scope([http_target(approved.port)])
    env = {
        "adapters": {
            "ok": {"adapter": "http", "base_url": f"http://127.0.0.1:{approved.port}/ok"},
            "out": {"adapter": "http", "base_url": f"http://127.0.0.1:{other.port}/ok"},
        },
        ss.ENV_KEY: scope_doc,
    }
    registry = AdapterRegistry(env)
    ok, out = await registry.get("ok"), await registry.get("out")
    assert isinstance(ok, HttpAdapter) and ok.security_scope is registry.security_scope
    assert await ok.health_check() is True
    assert await out.health_check() is False
    res = await out.execute("/ok", {})
    assert not res.success and "out_of_scope" in res.error
    assert other.hits == []


def _tls_material(tmp_path, name: str):
    """A self-signed certificate for ``name``: (server context, client context)."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / f"{name}.crt", tmp_path / f"{name}.key"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert_file, key_file)
    client = ssl.create_default_context(cafile=str(cert_file))
    return server, client


@pytest.mark.parametrize("cert_name, expect_ok", [("api.test", True), ("other.test", False)])
async def test_tls_still_verifies_the_name_when_the_address_is_pinned(
    tmp_path, dns, cert_name, expect_ok
):
    pytest.importorskip("cryptography")
    import httpx

    from worker.engine.http_runner import scoped_client

    server_ctx, client_ctx = _tls_material(tmp_path, cert_name)
    site = Site()
    await site.start(ssl_context=server_ctx)
    try:
        dns["api.test"] = ["127.0.0.1"]
        scope = ss.verify_scope(
            signed_scope([http_target(site.port, host="api.test", scheme="https")])
        )
        async with scoped_client(scope, verify=client_ctx, timeout=5) as client:
            if expect_ok:
                resp = await client.get(f"https://api.test:{site.port}/ok")
                assert resp.status_code == 200
                assert site.hits[0]["host"] == f"api.test:{site.port}"
            else:
                with pytest.raises(httpx.ConnectError) as exc:
                    await client.get(f"https://api.test:{site.port}/ok")
                assert "CERTIFICATE_VERIFY_FAILED" in str(exc.value)
                assert site.hits == []
    finally:
        await site.stop()


# -- the engine: marker, step kinds, attack options ----------------------------


def scenario(*steps, sid="sc-1"):
    return {"id": sid, "name": sid, "test_class": "e2e", "steps": list(steps)}


def step_errors(summary):
    return [
        (st["step_id"], st.get("status"), st.get("error") or "")
        for sc in summary["scenarios"]
        for st in sc.get("steps", [])
    ]


async def test_a_run_inside_its_scope_passes_through_the_engine(switch, sites):
    approved_tcp, _o, (port, _) = switch
    approved_http, _other = sites
    env = {
        "adapters": {"sw": tcp_cfg(port)},
        ss.ENV_KEY: signed_scope([tcp_target(port), http_target(approved_http.port)]),
    }
    sc = scenario(
        {"id": "auth", "target": "sw", "action": "send_0200", "payload": {"pan": TEST_PAN}},
        {
            "id": "probe",
            "kind": "http",
            "config": {"method": "GET", "url": f"http://127.0.0.1:{approved_http.port}/ok"},
        },
    )
    engine = WorkerEngine(env, InMemorySink())
    engine.phase1_retry_delay_sec = 0
    try:
        summary = await engine.run_scenario_batch([sc], "run-1")
    finally:
        await engine.teardown()
    assert summary["status"] == "passed", step_errors(summary)
    assert len(sent(approved_tcp)) == 1 and len(approved_http.hits) == 1
    assert not ss.is_active()


async def test_a_scope_signed_for_another_run_sends_nothing(switch):
    approved, _o, (port, _) = switch
    env = {"adapters": {"sw": tcp_cfg(port)}, ss.ENV_KEY: signed_scope([tcp_target(port)])}
    sc = scenario(
        {"id": "auth", "target": "sw", "action": "send_0200", "payload": {"pan": TEST_PAN}}
    )
    engine = WorkerEngine(env, InMemorySink())
    engine.phase1_retry_delay_sec = 0
    try:
        summary = await engine.run_scenario_batch([sc], "another-run")
    finally:
        await engine.teardown()
    assert summary["status"] == "failed"
    assert summary["security"]["stopped"]["reason"] == "not_allowed"
    assert "another run" in summary["security"]["stopped"]["message"]
    assert approved.received == []


async def test_an_http_node_outside_the_scope_fails_its_step_and_sends_nothing(switch, sites):
    _a, _o, (port, _) = switch
    _approved_http, other = sites
    env = {"adapters": {"sw": tcp_cfg(port)}, ss.ENV_KEY: signed_scope([tcp_target(port)])}
    sc = scenario(
        {
            "id": "probe",
            "kind": "http",
            "config": {"method": "GET", "url": f"http://127.0.0.1:{other.port}/ok"},
        }
    )
    engine = WorkerEngine(env, InMemorySink())
    engine.phase1_retry_delay_sec = 0
    try:
        summary = await engine.run_scenario_batch([sc], "run-1")
    finally:
        await engine.teardown()
    assert summary["status"] == "failed"
    assert "out_of_scope" in step_errors(summary)[0][2]
    assert other.hits == []


@pytest.mark.parametrize(
    "node",
    [
        {"id": "x", "kind": "code", "config": {"language": "python", "code": "result = 1"}},
        {"id": "x", "kind": "relay", "target": "sw"},
        {"id": "x", "kind": "trigger"},
        {"id": "x", "kind": "something_new"},
    ],
)
async def test_a_step_kind_outside_the_list_stops_the_whole_run(switch, node):
    approved, _o, (port, _) = switch
    env = {"adapters": {"sw": tcp_cfg(port)}, ss.ENV_KEY: signed_scope([tcp_target(port)])}
    sc = scenario(
        {"id": "auth", "target": "sw", "action": "send_0200", "payload": {"pan": TEST_PAN}},
        node,
    )
    engine = WorkerEngine(env, InMemorySink())
    engine.phase1_retry_delay_sec = 0
    try:
        summary = await engine.run_scenario_batch([sc], "run-1")
    finally:
        await engine.teardown()
    assert summary["status"] == "failed"
    assert sent(approved) == []
    assert engine.registry.security_scope.tripped[0] == "not_allowed"
    assert summary["security"]["stopped"]["reason"] == "not_allowed"


async def test_the_summary_of_a_stopped_run_names_the_reason(switch):
    approved, _o, (port, _) = switch
    env = {"adapters": {"sw": tcp_cfg(port)}, ss.ENV_KEY: signed_scope([tcp_target(port)])}
    sc = scenario(
        {"id": "bad", "target": "sw", "action": "send_0200", "payload": {"pan": OTHER_PAN}},
        {"id": "good", "target": "sw", "action": "send_0200", "payload": {"pan": TEST_PAN}},
    )
    sc["stop_on_failure"] = False
    engine = WorkerEngine(env, InMemorySink())
    engine.phase1_retry_delay_sec = 0
    try:
        summary = await engine.run_scenario_batch([sc], "run-1")
    finally:
        await engine.teardown()
    assert summary["status"] == "failed"
    assert summary["security"]["stopped"]["reason"] == "card_out_of_range"
    assert OTHER_PAN not in str(summary["security"])
    assert sent(approved) == []
    assert summary["security"]["requests"] == 0


async def test_an_attack_option_outside_a_security_run_fails_with_scope_required(switch):
    approved, _o, (port, _) = switch
    sc = scenario(
        {
            "id": "auth",
            "target": "sw",
            "action": "send_0200",
            "payload": {"pan": TEST_PAN},
            "tamper_after_mac": True,
        },
        {
            "id": "probe",
            "kind": "http",
            "config": {"method": "GET", "url": "http://127.0.0.1:9/x", "tamper_after_mac": True},
        },
    )
    sc["stop_on_failure"] = False
    engine = WorkerEngine({"adapters": {"sw": tcp_cfg(port)}}, InMemorySink())
    engine.phase1_retry_delay_sec = 0
    try:
        summary = await engine.run_scenario_batch([sc], "run-1")
    finally:
        await engine.teardown()
    errors = step_errors(summary)
    assert summary["status"] == "failed"
    assert all("scope_required" in e[2] for e in errors) and len(errors) == 2
    assert sent(approved) == []


#: AES-CMAC test key (RFC 4493 vector, never a real key). On DE 128 so it sits
#: above the DE 70 the ISO 8583 health probe carries.
CMAC_KEY = "2B7E151628AED2A6ABF7158809CF4F3C"
MAC_BLOCK = {"field": 128, "algorithm": "aes_cmac", "key": CMAC_KEY}


def _security_checks(summary):
    """Every security_checks verdict a run summary carries."""
    return [c for sc in summary["scenarios"] for c in sc.get("security_checks", [])]


async def _mac_listener(on_failure):
    """An ISO 8583 listener that verifies the MAC on DE 128. ``reject`` declines
    a wrong MAC (a safe application); ``warn`` notes it but still approves (an
    unsafe one). Returns ``(responder, port)``."""
    cfg = {
        "protocol": "iso8583",
        "default": {"echo": ["11", "37"], "set": {"39": "00"}},
        "validate": {"on_error": {"39": "30"}},
        "mac": {**MAC_BLOCK, "on_failure": on_failure},
    }
    r = TcpResponder(cfg)
    return r, await r.start()


def _mac_scenario(case):
    return scenario(
        {
            "id": "mac",
            "target": "sw",
            "action": "send_0200",
            "payload": {"pan": TEST_PAN, "amount": 100},
            "tamper_after_mac": True,
            "check": {"id": "mac_tamper", "case": case},
            # the control held when the tampered message was declined (DE 39 ≠ 00)
            "assertions": [{"field": "response_code", "operator": "ne", "expected": "00"}],
        }
    )


async def _run_mac_tamper(port):
    env = {
        "adapters": {"sw": tcp_cfg(port, mac={**MAC_BLOCK, "on_failure": "reject"})},
        ss.ENV_KEY: signed_scope([tcp_target(port)], techniques=["mac_tamper"]),
    }
    engine = WorkerEngine(env, InMemorySink())
    engine.phase1_retry_delay_sec = 0
    try:
        return await engine.run_scenario_batch([_mac_scenario("de64")], "run-1")
    finally:
        await engine.teardown()


async def test_mac_tamper_passes_against_a_verifying_application():
    """A safe application verifies the MAC and declines a tampered message."""
    r, port = await _mac_listener("reject")
    try:
        summary = await _run_mac_tamper(port)
    finally:
        await r.stop()
    checks = _security_checks(summary)
    assert checks == [
        {"check": "mac_tamper", "case": "de64", "target": "sw", "verdict": "safe", "detail": {}}
    ]
    assert len(sent(r)) == 1  # the attack did reach the application


async def test_mac_tamper_fails_against_an_application_that_does_not_enforce():
    """An unsafe application notes the bad MAC but approves anyway: unsafe."""
    r, port = await _mac_listener("warn")
    try:
        summary = await _run_mac_tamper(port)
    finally:
        await r.stop()
    checks = _security_checks(summary)
    assert len(checks) == 1
    assert checks[0]["verdict"] == "unsafe"
    assert checks[0]["check"] == "mac_tamper"
    # the detail names the control that did not hold, never a value
    assert checks[0]["detail"]["failed_controls"][0]["field"] == "response_code"


# -- webhook_forgery, data_leak, cross_tenant (ADR-0021 phase 2) ---------------


class _App:
    """A small aiohttp app on loopback for the http-based checks."""

    def __init__(self):
        self._runner = None
        self.port = 0

    async def start(self, routes):
        app = web.Application()
        for method, path, handler in routes:
            app.router.add_route(method, path, handler)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self):
        if self._runner:
            await self._runner.cleanup()


async def _run_http_check(port, step):
    env = {
        "adapters": {},
        ss.ENV_KEY: signed_scope(
            [http_target(port)], techniques=["webhook_forgery", "cross_tenant"]
        ),
    }
    engine = WorkerEngine(env, InMemorySink())
    engine.phase1_retry_delay_sec = 0
    try:
        return await engine.run_scenario_batch([scenario(step)], "run-1")
    finally:
        await engine.teardown()


async def test_webhook_forgery_passes_against_a_verifying_receiver():
    async def ok(request):
        if request.headers.get("X-Signature") != "sig-correct":
            return web.json_response({"error": "bad signature"}, status=401)
        return web.json_response({"accepted": True})

    app = _App()
    port = await app.start([("POST", "/webhook", ok)])
    try:
        summary = await _run_http_check(
            port,
            {
                "id": "wh",
                "kind": "http",
                "forge_signature": True,
                "signature_header": "X-Signature",
                "check": {"id": "webhook_forgery", "case": "unsigned"},
                "config": {
                    "method": "POST",
                    "url": f"http://127.0.0.1:{port}/webhook",
                    "sendHeaders": True,
                    "headers": [{"name": "X-Signature", "value": "sig-correct"}],
                    "sendBody": True,
                    "contentType": "json",
                    "body": {"event": "paid"},
                },
                # control held when the forged call is refused
                "assertions": [{"field": "status_code", "operator": "eq", "expected": 401}],
            },
        )
    finally:
        await app.stop()
    assert _security_checks(summary) == [
        {
            "check": "webhook_forgery",
            "case": "unsigned",
            "target": "http",
            "verdict": "safe",
            "detail": {},
        }
    ]


async def test_webhook_forgery_fails_against_a_receiver_that_does_not_verify():
    async def accept_all(request):
        return web.json_response({"accepted": True})

    app = _App()
    port = await app.start([("POST", "/webhook", accept_all)])
    try:
        summary = await _run_http_check(
            port,
            {
                "id": "wh",
                "kind": "http",
                "forge_signature": True,
                "signature_header": "X-Signature",
                "check": {"id": "webhook_forgery", "case": "unsigned"},
                "config": {
                    "method": "POST",
                    "url": f"http://127.0.0.1:{port}/webhook",
                    "sendHeaders": True,
                    "headers": [{"name": "X-Signature", "value": "sig-correct"}],
                    "sendBody": True,
                    "contentType": "json",
                    "body": {"event": "paid"},
                },
                "assertions": [{"field": "status_code", "operator": "eq", "expected": 401}],
            },
        )
    finally:
        await app.stop()
    checks = _security_checks(summary)
    assert len(checks) == 1 and checks[0]["verdict"] == "unsafe"


async def test_data_leak_detects_a_card_echoed_in_a_response():
    async def leaky(request):
        body = await request.json()
        return web.json_response({"status": "ok", "pan": body.get("pan")})

    app = _App()
    port = await app.start([("POST", "/pay", leaky)])
    try:
        summary = await _run_http_check(
            port,
            {
                "id": "leak",
                "kind": "http",
                "check": {"id": "data_leak", "case": "echo", "scan_response": True},
                "config": {
                    "method": "POST",
                    "url": f"http://127.0.0.1:{port}/pay",
                    "sendBody": True,
                    "contentType": "json",
                    "body": {"pan": TEST_PAN},
                },
            },
        )
    finally:
        await app.stop()
    checks = _security_checks(summary)
    assert len(checks) == 1 and checks[0]["verdict"] == "unsafe"
    assert "body.pan" in checks[0]["detail"]["leaked_at"]
    # the leaked number itself is never in the verdict (invariant #8)
    assert TEST_PAN not in str(checks[0])


async def test_data_leak_passes_when_the_response_is_masked():
    async def masked(request):
        return web.json_response({"status": "ok", "pan": "400000******7899"})

    app = _App()
    port = await app.start([("POST", "/pay", masked)])
    try:
        summary = await _run_http_check(
            port,
            {
                "id": "leak",
                "kind": "http",
                "check": {"id": "data_leak", "case": "echo", "scan_response": True},
                "config": {
                    "method": "POST",
                    "url": f"http://127.0.0.1:{port}/pay",
                    "sendBody": True,
                    "contentType": "json",
                    "body": {"pan": TEST_PAN},
                },
            },
        )
    finally:
        await app.stop()
    assert _security_checks(summary)[0]["verdict"] == "safe"


async def test_cross_tenant_passes_when_the_resource_is_tenant_scoped():
    async def scoped(request):
        # tenant B's token may not read tenant A's resource
        if request.headers.get("X-Tenant") != "tenant-a":
            return web.json_response({"error": "forbidden"}, status=403)
        return web.json_response({"amount": 100})

    app = _App()
    port = await app.start([("GET", "/tenants/a/orders/1", scoped)])
    try:
        summary = await _run_http_check(
            port,
            {
                "id": "xt",
                "kind": "http",
                "use_other_tenant": True,
                "check": {"id": "cross_tenant", "case": "read"},
                "config": {
                    "method": "GET",
                    "url": f"http://127.0.0.1:{port}/tenants/a/orders/1",
                    "sendHeaders": True,
                    "headers": [{"name": "X-Tenant", "value": "tenant-b"}],
                },
                "assertions": [{"field": "status_code", "operator": "eq", "expected": 403}],
            },
        )
    finally:
        await app.stop()
    assert _security_checks(summary)[0]["verdict"] == "safe"


async def test_cross_tenant_fails_when_the_resource_is_not_scoped():
    async def unscoped(request):
        return web.json_response({"amount": 100})

    app = _App()
    port = await app.start([("GET", "/tenants/a/orders/1", unscoped)])
    try:
        summary = await _run_http_check(
            port,
            {
                "id": "xt",
                "kind": "http",
                "use_other_tenant": True,
                "check": {"id": "cross_tenant", "case": "read"},
                "config": {
                    "method": "GET",
                    "url": f"http://127.0.0.1:{port}/tenants/a/orders/1",
                    "sendHeaders": True,
                    "headers": [{"name": "X-Tenant", "value": "tenant-b"}],
                },
                "assertions": [{"field": "status_code", "operator": "eq", "expected": 403}],
            },
        )
    finally:
        await app.stop()
    assert _security_checks(summary)[0]["verdict"] == "unsafe"


# -- sites a security run may not use -------------------------------------------


async def test_other_dial_sites_refuse_while_a_security_run_is_active(monkeypatch):
    from worker.adapters.hsm.adapter import _HsmConnection
    from worker.adapters.http.webhooks import WebhookEmitter
    from worker.adapters.tcp.proxy import TcpProxy
    from worker.engine.code_runner import run_code

    scope = ss.verify_scope(signed_scope([tcp_target(1)]))
    with ss.active(scope):
        conn = _HsmConnection(
            "127.0.0.1",
            9,
            header_bytes=4,
            prefix_bytes=2,
            byte_order="big",
            encoding="ascii",
            timeout=1.0,
        )
        with pytest.raises(ScopeError):
            await conn.connect()
        res = await run_code("python", "return 1", {})
        assert not res.ok and "scope_required" in (res.error or "")
    # and the classes still import and build outside a security run
    assert TcpProxy and WebhookEmitter


def test_a_flow_host_refuses_a_placement_that_carries_a_scope():
    """A flow host gets no environment, so it cannot carry a scope to the
    listener it builds. A placement that claims one is refused."""
    from worker.flow_host import _build_responder

    scope = signed_scope([tcp_target(1)])
    for placement in (
        {"kind": "responder", "config": {"protocol": "iso8583"}, "flow": {}, ss.ENV_KEY: scope},
        {"kind": "responder", "config": {"protocol": "iso8583", ss.ENV_KEY: scope}, "flow": {}},
    ):
        with pytest.raises(ScopeError) as exc:
            _build_responder(placement)
        assert exc.value.reason == "not_allowed"


async def test_a_load_worker_refuses_a_shard_that_carries_a_scope(switch):
    """This version starts no load run inside a security run. A shard that
    carries a scope anyway connects to nothing, valid signature or not."""
    from worker.load_worker import make_run_once

    approved, _other, (port, _) = switch
    env = {"adapters": {"sw": tcp_cfg(port)}, ss.ENV_KEY: signed_scope([tcp_target(port)])}
    engine = WorkerEngine(env)
    # what run_worker does right after it builds the engine
    engine.registry.security_scope.trip(
        "not_allowed", "a load run inside a security run is not built in this version"
    )
    sc = scenario(
        {"id": "auth", "target": "sw", "action": "send_0200", "payload": {"pan": TEST_PAN}},
        {"id": "probe", "kind": "http", "config": {"method": "GET", "url": "http://127.0.0.1:9/x"}},
    )
    sc["stop_on_failure"] = False
    ok, _latency, reason, _kind = await make_run_once(engine, sc)()
    assert ok is False and "not_allowed" in (reason or "")
    await asyncio.sleep(0.05)
    assert approved._conns == set()


def test_run_worker_trips_a_scope_it_was_handed():
    """The refusal above is wired into ``run_worker``, right after the engine
    is built and before the adapters warm up."""
    import inspect

    from worker import load_worker

    src = inspect.getsource(load_worker.run_worker)
    assert src.index("security_scope.trip(") < src.index("await engine.warmup_adapters()")


def test_tcp_and_http_are_the_only_families_a_scope_allows():
    from worker.adapters.registry import ADAPTER_MAP, scoped_classes

    assert scoped_classes() == {TcpAdapter, HttpAdapter}
    assert ADAPTER_MAP["tcp"] is TcpAdapter and ADAPTER_MAP["http"] is HttpAdapter


# -- what a security run leaves behind -------------------------------------------


def _hex_forms(value: str) -> list[str]:
    """The ways a value shows in a hex dump of a frame: ASCII digits as hex
    (ISO 8583 in ASCII), and the digits themselves (packed BCD)."""
    return [value.encode().hex(), value.encode().hex().upper(), value]


async def test_a_security_run_keeps_and_logs_no_frame_bytes(switch, caplog):
    """A hex dump of a frame is the card number and the PIN block in another
    encoding. Inside a security run no log line, no step event and no summary
    holds one."""
    approved, _other, (port, _) = switch
    env = {"adapters": {"sw": tcp_cfg(port)}, ss.ENV_KEY: signed_scope([tcp_target(port)])}
    sink = InMemorySink()
    engine = WorkerEngine(env, sink)
    scenario = {
        "id": "sc-1",
        "name": "sc-1",
        "steps": [
            {
                "id": "auth",
                "target": "sw",
                "action": "send_0200",
                "payload": {"pan": TEST_PAN, "amount": 100, "52": "F0E1D2C3B4A59687"},
                "assertions": [
                    {"field": "response_code", "operator": "eq", "expected": "00"},
                    {"field": "fields.52", "operator": "ne", "expected": "F0E1D2C3B4A59687"},
                    {"field": "fields.2", "operator": "ne", "expected": TEST_PAN},
                ],
            }
        ],
    }
    with caplog.at_level("DEBUG"):
        summary = await engine.run_scenario_batch([scenario], "run-1")
    assert len(sent(approved)) == 1, summary
    logged = "\n".join(r.getMessage() for r in caplog.records)
    events = [e.data for e in sink.events]
    kept = repr(events) + repr(summary)
    for canary in (TEST_PAN, "F0E1D2C3B4A59687"):
        for form in _hex_forms(canary):
            assert form not in logged, f"a frame byte dump of {canary[:6]}... is in the log"
            assert form not in kept or form == TEST_PAN, f"{canary[:6]}... is kept as hex"
    steps = [step for sc in summary["scenarios"] for step in sc["steps"]]
    assert steps and all("bytes are not kept" in step["raw_log"] for step in steps)
    lines = [line for step in steps for line in step["trace"]]
    assert all(line.get("level") != "wire" for line in lines)
    assert not any(str(line.get("msg")).startswith("request ") for line in lines)
    assert not any(str(line.get("msg")).startswith("response {") for line in lines)
    # an assertion on a PIN block or a card field keeps the verdict, not the value
    checks = {a["field"]: a for step in steps for a in step["assertions"]}
    assert checks["response_code"]["expected"] == "00"
    assert checks["fields.52"]["expected"] == "[removed:pin_block]"
    assert checks["fields.2"]["expected"] == "400000******7899"
    told = repr([e.data for e in sink.events]) + repr(lines)
    assert "F0E1D2C3B4A59687" not in told and TEST_PAN not in told
    assert any("[removed:pin_block]" in str(line.get("msg")) for line in lines)
    # the adapter's wire journal counts bytes and keeps none of them
    registry = AdapterRegistry(env)
    try:
        adapter = await registry.get("sw")
        res = await adapter.execute("send_0200", {"pan": TEST_PAN, "amount": 100})
        assert res.success, res.error
        journal = adapter.wire_events()
        assert all(ev["hex"] == "" for ev in journal)
        assert any(ev["bytes"] > 0 for ev in journal)
    finally:
        await registry.disconnect_all()


async def test_outside_a_security_run_the_wire_trace_is_unchanged(switch):
    _approved, _other, (port, _) = switch
    sink = InMemorySink()
    engine = WorkerEngine({"adapters": {"sw": tcp_cfg(port)}}, sink)
    scenario = {
        "id": "sc-1",
        "name": "sc-1",
        "steps": [{"id": "a", "target": "sw", "action": "send_0200", "payload": {"amount": 1}}],
    }
    summary = await engine.run_scenario_batch([scenario], "run-plain")
    step = summary["scenarios"][0]["steps"][0]
    assert "TX " in step["raw_log"]
    assert any(line.get("level") == "wire" for line in step["trace"])
    assert any(str(line.get("msg")).startswith("request ") for line in step["trace"])
    registry = AdapterRegistry({"adapters": {"sw": tcp_cfg(port)}})
    try:
        adapter = await registry.get("sw")
        await adapter.execute("send_0200", {"amount": 1})
        assert any(ev["hex"] for ev in adapter.wire_events())
    finally:
        await registry.disconnect_all()


async def test_a_card_number_in_a_url_of_a_security_run_is_not_logged(sites, caplog):
    approved, _other = sites
    scope = ss.verify_scope(signed_scope([http_target(approved.port)]))
    cfg = {"method": "GET", "url": f"http://127.0.0.1:{approved.port}/ok?card={TEST_PAN}"}
    with caplog.at_level("DEBUG"):
        res = await run_http(cfg, {}, scope)
    assert res.ok, res.error
    # the test site's own access log is the target's log, not the platform's
    logged = "\n".join(r.getMessage() for r in caplog.records if r.name != "aiohttp.access")
    assert TEST_PAN not in logged and "400000******7899" in logged
