"""The security module's API (ADR-0021 phase 1): records, the class of an
environment, the start and the stop of a security run, the audit.

Phase 1 builds no attack. A security run here executes a saved scenario
inside the fence, so these tests prove the fence: every refusal of the ADR's
list answers before anything connects, and a run that is allowed reaches the
approved endpoint and nothing else.

The registry (scenario-service) is replaced by a table in memory. Sockets are
real and on loopback. Card numbers are test numbers.
"""

import asyncio
import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone

os.environ["DISABLE_SCHEDULER"] = "1"

import httpx  # noqa: E402
import jwt  # noqa: E402
import pytest  # noqa: E402

from orchestrator.api import auth as orch_auth  # noqa: E402
from orchestrator.api import main as m  # noqa: E402
from orchestrator.api.security import resolve, routes  # noqa: E402
from payprobe_common import security_scope as sc  # noqa: E402
from worker.adapters.tcp.responder import TcpResponder  # noqa: E402

#: made for this test session; never a real secret
SECRET = secrets.token_hex(32)
TEST_PAN = "4000001234567899"
OTHER_PAN = "5555555555554444"
ENV = "sit"


def token(sub: str | None, *roles: str, **extra) -> str:
    claims = {"roles": list(roles), "exp": int(time.time()) + 600, **extra}
    if sub is not None:
        claims["sub"] = sub
    return jwt.encode(claims, SECRET, algorithm="HS256")


ALICE = token("alice", "operator")           # creates and starts
BOB = token("bob", "security")               # approves
ADMIN = token("root", "admin")               # classifies
VIEWER = token("vic", "viewer")
BOTH = token("carol", "operator", "security")


def _missing(url: str) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", url)
    return httpx.HTTPStatusError(
        "404", request=request,
        response=httpx.Response(404, json={"detail": "no such record"}, request=request))


class Registry:
    """What scenario-service would answer."""

    def __init__(self) -> None:
        self.environments: dict[str, dict] = {}
        self.connections: list[dict] = []
        self.scenarios: dict[str, dict] = {}
        self.bin_ranges: list[dict] = [
            {"name": "test-visa", "bin": "400000", "length": 16, "brand": "visa",
             "description": ""},
        ]
        self.down = False
        self.calls: list[str] = []

    async def get(self, url: str):
        self.calls.append(url)
        if self.down:
            raise httpx.ConnectError("registry is down")
        path = url[len(m.SCENARIO_API_URL):]
        if path == "/environments":
            return [json.loads(json.dumps(e)) for e in self.environments.values()]
        if path.startswith("/environments/"):
            doc = self.environments.get(path.split("/", 2)[2])
            if doc is None:
                raise _missing(url)
            return json.loads(json.dumps(doc))
        if path == "/connections":
            return json.loads(json.dumps(self.connections))
        if path == "/test-data/bin-ranges":
            return list(self.bin_ranges)
        if path.startswith("/scenarios/") and path.endswith("/variables"):
            return {"effective": {}, "secret_values": []}
        if path.startswith("/scenarios/"):
            doc = self.scenarios.get(path.split("/", 2)[2])
            if doc is None:
                raise _missing(url)
            return json.loads(json.dumps(doc))
        raise _missing(url)

    def environment(self, name: str = ENV, uid: str = "uid-1", **over) -> dict:
        doc = {"key": name, "name": name, "description": "", "registry_uid": uid,
               "adapters": {}, **over}
        self.environments[name] = doc
        return doc


class Stack:
    def __init__(self, registry: Registry, dns: dict) -> None:
        self.registry = registry
        self.dns = dns

    async def call(self, method: str, path: str, who: str | None = None, body=None):
        headers = {"Authorization": f"Bearer {who}"} if who else {}
        transport = httpx.ASGITransport(app=m.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://orch") as client:
            return await client.request(method, path, headers=headers, json=body)

    async def classify(self, cls: str | None = "test", name: str = ENV, who: str = ADMIN):
        return await self.call(
            "PUT", f"/security/environments/{name}/classification", who,
            {"classification": cls})

    def draft(self, port: int, **over) -> dict:
        doc = {
            "name": "switch test", "owner": "payments team", "environment": ENV,
            "targets": [{"scheme": "tcp", "host": "127.0.0.1", "port": port}],
            "techniques": [], "test_card_ranges": ["test-visa"],
            "not_after": resolve.iso(datetime.now(timezone.utc) + timedelta(days=1)),
            "limits": {"max_rps": 50, "max_requests": 100, "max_duration_s": 60},
        }
        doc.update(over)
        return doc

    async def approved(self, port: int, creator: str = ALICE, approver: str = BOB, **over):
        """A record that is created, on a ``test`` environment, and approved."""
        created = await self.call("POST", "/security/records", creator, self.draft(port, **over))
        assert created.status_code == 201, created.text
        res = await self.classify()
        assert res.status_code == 200, res.text
        done = await self.call(
            "POST", f"/security/records/{created.json()['id']}/approve", approver)
        assert done.status_code == 200, done.text
        return done.json()

    async def start(self, record_id: str, *ids: str, who: str = ALICE, **extra):
        return await self.call("POST", "/security/runs", who,
                               {"record_id": record_id, "scenario_ids": list(ids), **extra})

    async def finished(self, run_id: str) -> dict:
        task = m.RUNS[run_id].task
        await asyncio.wait([task], timeout=20)
        return routes.store().get_run(run_id)

    def actions(self) -> list[str]:
        return [r["action"] for r in reversed(routes.store().audit_rows(limit=500))]


@pytest.fixture
def stack(monkeypatch):
    """The module on, identities trusted (a real secret outside dev), an
    empty store, an empty registry."""
    monkeypatch.setenv("PAYPROBE_SECURITY_MODULE", "1")
    monkeypatch.setenv("PAYPROBE_ENV", "production")
    monkeypatch.setenv("AUTH_JWT_SECRET", SECRET)
    monkeypatch.delenv("API_TOKEN", raising=False)
    monkeypatch.delenv("AUTH_JWT_PUBLIC_KEY", raising=False)
    registry = Registry()
    monkeypatch.setattr(m, "_http_get_json", registry.get)
    table: dict[str, list[str]] = {}

    async def resolver(host: str, port: int) -> list[str]:
        if host not in table:
            raise OSError(f"no such host {host}")
        return list(table[host])

    monkeypatch.setattr(sc, "RESOLVER", resolver)
    routes.reset_store(":memory:")
    yield Stack(registry, table)
    routes.reset_store(":memory:")


@pytest.fixture
async def switch():
    """Two ISO 8583 listeners on loopback: the approved one and another."""
    rule = {"protocol": "iso8583", "default": {"echo": ["11", "37"], "set": {"39": "00"}}}
    approved, other = TcpResponder(dict(rule)), TcpResponder(dict(rule))
    ports = (await approved.start(), await other.start())
    yield approved, other, ports
    await approved.stop()
    await other.stop()


def sent(responder) -> list[dict]:
    """What a run sent: the 0800 echo of a health check is not a request."""
    return [msg for msg in responder.received if msg.get("mti") != "0800"]


def tcp_cfg(port: int, host: str = "127.0.0.1", **over) -> dict:
    return {"adapter": "tcp", "protocol": "iso8583", "host": host, "port": port,
            "sign_on": {"enabled": False}, "reconnect": {"enabled": False},
            "response_timeout_sec": 2, "connect_timeout_sec": 2, **over}


def scenario(sid: str, *steps: dict) -> dict:
    return {"id": sid, "name": sid, "steps": list(steps)}


def auth_step(pan: str = TEST_PAN, sid: str = "auth", **over) -> dict:
    return {"id": sid, "target": "sw", "action": "send_0200",
            "payload": {"pan": pan, "amount": 100}, **over}


def world(stack: Stack, port: int, *steps: dict, **env_over) -> None:
    """An environment with one switch connection and one saved scenario."""
    stack.registry.environment(adapters={"sw": tcp_cfg(port)}, **env_over)
    stack.registry.scenarios["sc-1"] = scenario("sc-1", *(steps or (auth_step(),)))


# -- the setting ----------------------------------------------------------------


async def test_with_the_setting_off_modules_says_false_and_security_answers_404(stack, monkeypatch):
    monkeypatch.setenv("PAYPROBE_SECURITY_MODULE", "0")
    assert (await stack.call("GET", "/modules", VIEWER)).json() == {"security": False}
    for method, path in (("GET", "/security/state"), ("GET", "/security/records"),
                         ("POST", "/security/runs"), ("POST", "/security/stop-all"),
                         ("GET", "/security/audit")):
        res = await stack.call(method, path, ADMIN, {} if method == "POST" else None)
        assert res.status_code == 404, (method, path)
    monkeypatch.delenv("PAYPROBE_SECURITY_MODULE")
    assert (await stack.call("GET", "/security/state", ADMIN)).status_code == 404


async def test_with_the_setting_off_an_ordinary_run_never_opens_the_security_store(
        stack, monkeypatch):
    """An installation that never turns the module on must not depend on
    SECURITY_DB: not at start, not for a run, not for a cancel. Outside dev
    the default path is /data/security.db, which does not exist here."""
    monkeypatch.delenv("PAYPROBE_SECURITY_MODULE")
    monkeypatch.delenv("SECURITY_DB", raising=False)
    monkeypatch.setattr(routes, "_store", None)
    opened: list[str] = []
    real = routes.SecurityStore

    def spy(path, *args, **kwargs):
        opened.append(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(routes, "SecurityStore", spy)
    await m._open_security_store()
    stack.registry.environment(name="mock", adapters={}, mode="mock")
    body = {"environment": {"name": "mock", "mode": "mock", "adapters": {}},
            "scenarios": [scenario("plain", {"id": "w", "kind": "wait", "config": {"ms": 300}})]}
    res = await stack.call("POST", "/runs", ADMIN, body)
    assert res.status_code in (200, 201, 202), res.text
    run_id = res.json().get("run_id") or res.json().get("id")
    assert (await stack.call("POST", f"/runs/{run_id}/cancel", ADMIN)).status_code == 200
    task = m.RUNS[run_id].task
    await asyncio.wait([task], timeout=20)
    assert (await stack.call("GET", "/environments", ADMIN)).status_code == 200
    assert opened == [] and routes._store is None


async def test_with_the_setting_on_modules_says_true_and_a_call_without_a_token_is_401(stack):
    assert (await stack.call("GET", "/modules", VIEWER)).json() == {"security": True}
    for path in ("/security/state", "/security/records", "/security/audit", "/modules"):
        assert (await stack.call("GET", path)).status_code == 401, path
    assert (await stack.call("POST", "/security/stop-all")).status_code == 401
    assert routes.store().audit_rows() == []


async def test_a_fresh_start_holds_no_record_no_run_no_class_and_no_audit_row(stack):
    stack.registry.environment()
    assert (await stack.call("GET", "/security/records", VIEWER)).json() == []
    assert (await stack.call("GET", "/security/runs", VIEWER)).json() == []
    assert (await stack.call("GET", "/security/audit", VIEWER)).json()["rows"] == []
    overview = (await stack.call("GET", "/security/overview", VIEWER)).json()
    assert [(e["name"], e["classification"]) for e in overview["environments"]] == [(ENV, None)]
    assert overview["stopped"] is None and overview["running"] == 0
    state = (await stack.call("GET", "/security/state", VIEWER)).json()
    assert state["untrusted"] is None and state["stopped"] is None
    assert state["ceilings"] == {"max_rps": 50, "max_requests": 20000,
                                 "max_duration_s": 1800, "record_max_days": 30}


def test_the_store_is_a_file_outside_dev_and_memory_in_dev(monkeypatch):
    monkeypatch.delenv("SECURITY_DB", raising=False)
    monkeypatch.setenv("PAYPROBE_ENV", "production")
    assert routes.default_db() == "/data/security.db"
    monkeypatch.setenv("PAYPROBE_ENV", "dev")
    assert routes.default_db() == ":memory:"
    monkeypatch.setenv("SECURITY_DB", "/var/lib/x.db")
    assert routes.default_db() == "/var/lib/x.db"


def test_a_store_file_that_cannot_be_opened_says_which_setting_to_fix(monkeypatch, tmp_path):
    monkeypatch.setenv("SECURITY_DB", str(tmp_path / "no-such-folder" / "security.db"))
    monkeypatch.setattr(routes, "_store", None)
    with pytest.raises(RuntimeError, match="SECURITY_DB"):
        routes.store()
    routes.reset_store(":memory:")


def test_the_module_on_with_a_store_in_memory_logs_one_warning(monkeypatch, caplog):
    monkeypatch.setenv("PAYPROBE_SECURITY_MODULE", "1")
    monkeypatch.setenv("PAYPROBE_ENV", "dev")
    monkeypatch.delenv("SECURITY_DB", raising=False)
    monkeypatch.setattr(routes, "_store", None)
    with caplog.at_level("WARNING", logger="payprobe.security"):
        routes.store()
        routes.store()
    assert [r for r in caplog.records if "SECURITY_DB is in memory" in r.message].__len__() == 1
    routes.reset_store(":memory:")


# -- the whole path --------------------------------------------------------------


async def test_an_approved_run_reaches_its_target_and_every_act_is_in_the_audit(stack, switch):
    approved, other, (port, _) = switch
    world(stack, port)
    record = await stack.approved(port)
    assert record["status"] == "approved" and record["approved_by"] == "bob"
    assert record["targets"] == [
        {"scheme": "tcp", "host": "127.0.0.1", "port": port, "addresses": ["127.0.0.1"]}]
    assert record["test_card_ranges"] == [
        {"name": "test-visa", "bin": "400000", "length": 16, "brand": "visa"}]

    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 201, res.text
    run_id = res.json()["run_id"]
    run = await stack.finished(run_id)
    summary = m.run_store.get(run_id)["summary"]
    assert run["status"] == "passed", summary
    assert len(sent(approved)) == 1 and other.received == []
    assert summary["security"] == {"record_id": record["id"], "requests": 1, "stopped": None}
    assert run["record_hash"] == record["content_hash"] and run["started_by"] == "alice"

    assert stack.actions() == ["record_created", "class_changed", "record_approved", "run_started"]
    check = (await stack.call("GET", "/security/audit/verify", VIEWER)).json()
    assert check["ok"] is True and check["rows"] == 4
    rows = (await stack.call("GET", "/security/audit", VIEWER)).json()["rows"]
    assert [(r["actor"], r["roles"]) for r in rows] == [
        ("alice", ["operator"]), ("bob", ["security"]), ("root", ["admin"]),
        ("alice", ["operator"])]
    assert all("dev" not in r["detail"] for r in rows)


async def test_what_a_security_run_keeps_holds_no_clear_card_number(stack, switch, caplog):
    _approved, _other, (port, _) = switch
    world(stack, port, auth_step(), {**auth_step(sid="pin"), "payload": {
        "pan": TEST_PAN, "amount": 100, "pin_block": "1A2B3C4D5E6F7081",
        "cvv": "987", "track2": f"{TEST_PAN}=30121010000012345678",
        "pin": "PIN-CANARY-7731", "pin_key": "0123456789ABCDEFFEDCBA9876543210",
        "52": "F0E1D2C3B4A59687"}})
    record = await stack.approved(port)
    with caplog.at_level("DEBUG"):
        run_id = (await stack.start(record["id"], "sc-1", label=f"retest {TEST_PAN}")
                  ).json()["run_id"]
        await stack.finished(run_id)
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert TEST_PAN not in logged and "1A2B3C4D5E6F7081" not in logged
    kept = json.dumps(m.run_store.get(run_id))
    assert "1A2B3C4D5E6F7081" not in kept and "30121010000012345678" not in kept
    assert '"987"' not in kept
    events = [entry async for entry in _events(run_id)]
    assert any(e.get("type") == "step.result" for e in events)
    assert TEST_PAN not in kept and TEST_PAN not in json.dumps(events)
    assert "400000******7899" in kept
    assert TEST_PAN not in json.dumps(routes.store().audit_rows(limit=500))
    assert TEST_PAN not in json.dumps(routes.store().list_runs())
    # every never-store class, in every place a security run leaves something
    module = json.dumps([routes.store().audit_rows(limit=500), routes.store().list_runs(),
                         routes.store().list_records()])
    shown = (await stack.call("GET", f"/runs/{run_id}", VIEWER)).text
    for canary in ("1A2B3C4D5E6F7081", "30121010000012345678", "PIN-CANARY-7731",
                   "0123456789ABCDEFFEDCBA9876543210", "F0E1D2C3B4A59687", TEST_PAN):
        # as typed, and as it shows in a hex dump of the frame
        for form in (canary, canary.encode().hex()):
            for place, text in (("log", logged), ("run record", kept),
                                ("module store", module), ("events", json.dumps(events)),
                                ("GET /runs/{id}", shown)):
                assert form not in text, f"{canary[:6]}... is in the {place}"
    assert "bytes are not kept in a security run" in shown


async def _events(run_id: str):
    for entry in m.backbone._events.get(run_id, []):
        yield entry.event if hasattr(entry, "event") else entry[1]


async def test_a_connection_from_the_registry_is_checked_like_an_inline_one(stack, switch):
    approved, other, (port, other_port) = switch
    stack.registry.environment()
    stack.registry.connections = [{"name": "issuer", **tcp_cfg(port), "mode": "client"}]
    stack.registry.scenarios["sc-1"] = scenario(
        "sc-1", auth_step(target="switch", config={"connection": "issuer"}))
    record = await stack.approved(port)
    run_id = (await stack.start(record["id"], "sc-1")).json()["run_id"]
    assert (await stack.finished(run_id))["status"] == "passed"
    assert len(sent(approved)) == 1

    # the same connection now points somewhere else: refused, and names the endpoint
    stack.registry.connections[0]["port"] = other_port
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403 and f"tcp://127.0.0.1:{other_port}" in res.json()["detail"]
    assert other.received == []


# -- refusals: the record ----------------------------------------------------------


async def test_no_record_a_draft_and_a_revoked_record_start_nothing(stack, switch):
    approved, _other, (port, _) = switch
    world(stack, port)
    res = await stack.start("nope", "sc-1")
    assert res.status_code == 403 and "no authorisation record" in res.json()["detail"]

    draft = (await stack.call("POST", "/security/records", ALICE, stack.draft(port))).json()
    res = await stack.start(draft["id"], "sc-1")
    assert res.status_code == 403 and "is draft" in res.json()["detail"]

    record = await stack.approved(port)
    assert (await stack.call(
        "POST", f"/security/records/{record['id']}/revoke", BOB)).json()["status"] == "revoked"
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403 and "is revoked" in res.json()["detail"]
    assert approved.received == [] and routes.store().list_runs() == []
    assert "run_started" not in stack.actions()


async def test_an_expired_record_and_one_not_yet_valid_start_nothing(stack, switch, monkeypatch):
    approved, _other, (port, _) = switch
    world(stack, port)
    record = await stack.approved(port)
    real = resolve._now
    monkeypatch.setattr(resolve, "_now", lambda: real() + timedelta(days=2))
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403 and "expired" in res.json()["detail"]
    shown = (await stack.call("GET", f"/security/records/{record['id']}", VIEWER)).json()
    assert shown["state"] == "expired"
    monkeypatch.setattr(resolve, "_now", lambda: real() - timedelta(days=2))
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403 and "not valid before" in res.json()["detail"]
    assert approved.received == []


async def test_a_card_number_typed_into_free_text_is_not_kept(stack, switch):
    """A record and an audit row are never deleted, so nothing a person
    types into them may hold a card number."""
    _a, _o, (port, _) = switch
    world(stack, port)
    await stack.classify()
    res = await stack.call(
        "PUT", f"/security/environments/{ENV}/classification", ADMIN,
        {"classification": "test", "reason": f"asked by the owner of card {OTHER_PAN}"})
    assert res.status_code == 200
    draft = (await stack.call("POST", "/security/records", ALICE, stack.draft(
        port, name=f"switch test {OTHER_PAN}", owner=f"team {OTHER_PAN}"))).json()
    assert draft["name"] == "switch test 555555******4444"
    await stack.call("POST", f"/security/records/{draft['id']}/approve", BOB)
    run_id = (await stack.start(draft["id"], "sc-1", label=f"case {OTHER_PAN}")).json()["run_id"]
    await stack.finished(run_id)
    everything = json.dumps([routes.store().audit_rows(limit=500), routes.store().list_records(),
                             routes.store().list_runs(), m.run_store.get(run_id)])
    assert OTHER_PAN not in everything and "555555******4444" in everything


async def test_an_environment_name_that_looks_like_card_data_is_not_stored(stack, switch):
    """The environment of a draft is kept as typed, so it is refused when
    the redactor would change it."""
    _a, _o, (port, _) = switch
    res = await stack.call("POST", "/security/records", ALICE,
                           stack.draft(port, environment=OTHER_PAN))
    assert res.status_code == 400 and "looks like card data" in res.json()["detail"]
    assert OTHER_PAN not in res.text
    assert routes.store().list_records() == [] and routes.store().audit_rows() == []


async def test_a_record_cannot_be_approved_for_more_than_thirty_days(stack, switch):
    _a, _o, (port, _) = switch
    stack.registry.environment()
    await stack.classify()
    late = resolve.iso(datetime.now(timezone.utc) + timedelta(days=31))
    draft = (await stack.call(
        "POST", "/security/records", ALICE, stack.draft(port, not_after=late))).json()
    res = await stack.call("POST", f"/security/records/{draft['id']}/approve", BOB)
    assert res.status_code == 400 and "30 days" in res.json()["detail"]


async def test_an_approved_record_cannot_be_changed_or_approved_twice(stack, switch):
    _a, _o, (port, _) = switch
    world(stack, port)
    record = await stack.approved(port)
    again = await stack.call("POST", f"/security/records/{record['id']}/approve", BOB)
    assert again.status_code == 409
    with pytest.raises(Exception, match="immutable"):
        routes.store()._db.execute(
            "UPDATE security_records SET doc = '{}' WHERE id = ?", (record["id"],))
    shown = (await stack.call("GET", f"/security/records/{record['id']}", VIEWER)).json()
    assert shown["hash_ok"] is True
    assert (await stack.call("PUT", f"/security/records/{record['id']}", ALICE, {})
            ).status_code in (404, 405)
    assert (await stack.call("DELETE", f"/security/records/{record['id']}", ALICE)
            ).status_code in (404, 405)


@pytest.mark.parametrize("change, text", [
    ({"targets": [{"scheme": "tcp", "host": "*.bank.test", "port": 1}]}, "not one host name"),
    ({"targets": [{"scheme": "tcp", "host": "10.0.0.0/24", "port": 1}]}, "not one host name"),
    ({"targets": [{"scheme": "tcp", "host": "10.0.0.1-9", "port": 1}]}, "not one host name"),
    ({"targets": [{"scheme": "tcp", "host": "h.test", "port": 70000}]}, "port"),
    ({"targets": [{"scheme": "udp", "host": "h.test", "port": 1}]}, "scheme"),
    ({"targets": []}, "at least one target"),
    ({"targets": [{"scheme": "https", "host": "api.stripe.com", "port": 443}]}, "provider"),
    ({"targets": [{"scheme": "https", "host": "x.adyen.com", "port": 443}]}, "provider"),
    ({"techniques": ["port_scan"]}, "techniques"),
    ({"test_card_ranges": ["nobody-registered-this"]}, "no test BIN range"),
    ({"limits": {"max_rps": 51}}, "max_rps is 51"),
    ({"limits": {"max_requests": 20001}}, "max_requests is 20001"),
    ({"limits": {"max_duration_s": 1801}}, "max_duration_s is 1801"),
    ({"limits": {"max_rps": 0}}, "at least 1"),
    ({"not_after": "2020-01-01T00:00:00Z"}, "past"),
    ({"not_after": "tomorrow"}, "ISO 8601"),
    ({"owner": ""}, "owner"),
    ({"approved_by": "alice"}, "unknown field"),
    ({"status": "approved"}, "unknown field"),
])
async def test_a_record_that_breaks_a_rule_is_not_created(stack, change, text):
    res = await stack.call("POST", "/security/records", ALICE, stack.draft(7001, **change))
    assert res.status_code == 400 and text in res.json()["detail"], res.text
    assert routes.store().list_records() == [] and routes.store().audit_rows() == []


async def test_a_target_at_the_address_of_a_provider_cannot_be_approved(stack):
    stack.registry.environment()
    await stack.classify()
    stack.dns["api.stripe.com"] = ["198.51.100.7"]
    stack.dns["innocent.test"] = ["198.51.100.7"]
    draft = (await stack.call("POST", "/security/records", ALICE, stack.draft(
        443, targets=[{"scheme": "https", "host": "innocent.test", "port": 443}]))).json()
    res = await stack.call("POST", f"/security/records/{draft['id']}/approve", BOB)
    assert res.status_code == 400 and "api.stripe.com" in res.json()["detail"]
    assert routes.store().get_record(draft["id"])["status"] == "draft"


async def test_a_target_that_does_not_resolve_cannot_be_approved(stack):
    stack.registry.environment()
    await stack.classify()
    draft = (await stack.call("POST", "/security/records", ALICE, stack.draft(
        7001, targets=[{"scheme": "tcp", "host": "gone.test", "port": 7001}]))).json()
    res = await stack.call("POST", f"/security/records/{draft['id']}/approve", BOB)
    assert res.status_code == 400 and "does not resolve" in res.json()["detail"]


# -- refusals: the endpoint ----------------------------------------------------------


async def test_a_host_or_a_port_that_is_not_on_the_record_starts_nothing(stack, switch):
    approved, other, (port, other_port) = switch
    world(stack, port)
    record = await stack.approved(port)

    stack.registry.environments[ENV]["adapters"]["sw"] = tcp_cfg(other_port)
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403
    assert f"tcp://127.0.0.1:{other_port} is not a target" in res.json()["detail"]

    stack.dns["elsewhere.test"] = ["127.0.0.1"]
    stack.registry.environments[ENV]["adapters"]["sw"] = tcp_cfg(port, host="elsewhere.test")
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403 and f"tcp://elsewhere.test:{port}" in res.json()["detail"]
    assert approved.received == [] and other.received == []
    assert routes.store().list_runs() == []


async def test_a_name_that_resolves_elsewhere_after_approval_starts_nothing(stack, switch):
    approved, _other, (port, _) = switch
    stack.dns["switch.test"] = ["127.0.0.1"]
    world(stack, port)
    stack.registry.environments[ENV]["adapters"]["sw"] = tcp_cfg(port, host="switch.test")
    record = await stack.approved(
        port, targets=[{"scheme": "tcp", "host": "switch.test", "port": port}])
    assert record["targets"][0]["addresses"] == ["127.0.0.1"]

    stack.dns["switch.test"] = ["127.0.0.2"]
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 409 and "approved with 127.0.0.1" in res.json()["detail"]
    assert approved.received == []

    stack.dns["switch.test"] = ["127.0.0.1"]
    run_id = (await stack.start(record["id"], "sc-1")).json()["run_id"]
    assert (await stack.finished(run_id))["status"] == "passed"


async def test_an_http_step_outside_the_record_starts_nothing(stack, switch):
    _a, _o, (port, _) = switch
    world(stack, port, auth_step(), {
        "id": "probe", "kind": "http",
        "config": {"method": "GET", "url": "http://127.0.0.1:9/ok"}})
    record = await stack.approved(port)
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403 and "http://127.0.0.1:9 is not a target" in res.json()["detail"]


async def test_an_http_step_whose_host_is_a_variable_starts_nothing(stack, switch):
    _a, _o, (port, _) = switch
    world(stack, port, {"id": "probe", "kind": "http",
                        "config": {"method": "GET", "url": "${vars.base}/ok"}})
    record = await stack.approved(port)
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 400 and "host is a variable" in res.json()["detail"]


# -- refusals: the environment -------------------------------------------------------


async def test_a_production_environment_is_never_attacked(stack, switch):
    approved, _other, (port, _) = switch
    world(stack, port)
    record = await stack.approved(port)
    await stack.classify("production")
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403 and "production" in res.json()["detail"]
    # and a record for it cannot be approved either
    draft = (await stack.call("POST", "/security/records", ALICE, stack.draft(port))).json()
    res = await stack.call("POST", f"/security/records/{draft['id']}/approve", BOB)
    assert res.status_code == 403 and "production" in res.json()["detail"]
    assert approved.received == []


async def test_an_unclassified_environment_is_refused_whatever_its_document_says(stack, switch):
    approved, _other, (port, _) = switch
    # a seeded or hand-written document that claims a class: the claim is not read
    world(stack, port, classification="test")
    draft = (await stack.call("POST", "/security/records", ALICE, stack.draft(port))).json()
    res = await stack.call("POST", f"/security/records/{draft['id']}/approve", BOB)
    assert res.status_code == 403 and "unclassified" in res.json()["detail"]

    record = await stack.approved(port)          # classified by an admin now
    await stack.classify(None)                    # and taken away again
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403 and "unclassified" in res.json()["detail"]
    assert approved.received == []


async def test_an_environment_made_again_under_the_same_name_has_no_class(stack, switch):
    approved, _other, (port, _) = switch
    world(stack, port)
    record = await stack.approved(port)
    world(stack, port, uid="uid-2")               # deleted and created again
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403 and "created again" in res.json()["detail"]
    shown = (await stack.call(
        "GET", f"/security/environments/{ENV}/classification", VIEWER)).json()
    assert shown["classification"] is None and shown["stale"] is True
    assert approved.received == []


async def test_an_environment_that_is_not_in_the_registry_has_no_class(stack):
    # "mock" exists as a bundled file of the orchestrator: it is not a record
    res = await stack.classify("test", name="mock")
    assert res.status_code == 403 and "not a record of the registry" in res.json()["detail"]
    assert routes.store().environment_class("mock") is None


async def test_only_an_admin_sets_the_class_and_the_change_is_audited(stack):
    stack.registry.environment()
    for who in (ALICE, BOB, VIEWER):
        assert (await stack.classify(who=who)).status_code == 403
    assert (await stack.classify("staging")).status_code == 400
    assert routes.store().audit_rows() == []
    assert (await stack.classify("test")).json()["classification"] == "test"
    assert (await stack.classify("production")).json()["classification"] == "production"
    rows = routes.store().audit_rows()
    assert [(r["action"], r["object"], r["detail"]["classification"], r["detail"]["was"])
            for r in rows] == [
        ("class_changed", f"environment:{ENV}", "production", "test"),
        ("class_changed", f"environment:{ENV}", "test", None)]
    assert rows[0]["detail"]["registry_uid"] == "uid-1"


async def test_the_environment_list_shows_the_class_of_registry_records_only(stack, monkeypatch):
    stack.registry.environment()
    stack.registry.environment("uat", uid="uid-9")
    await stack.classify("test")
    listed = {e["name"]: e for e in (await stack.call("GET", "/environments", VIEWER)).json()}
    assert listed[ENV]["classification"] == "test" and listed["uat"]["classification"] is None
    assert "classification" not in listed["mock"] and listed["mock"]["source"] == "bundled"
    monkeypatch.setenv("PAYPROBE_SECURITY_MODULE", "0")
    listed = {e["name"]: e for e in (await stack.call("GET", "/environments", VIEWER)).json()}
    assert "classification" not in listed[ENV]


@pytest.mark.parametrize("race", ["revoke", "production", "unclassify"])
async def test_a_revoke_or_a_new_class_while_a_start_is_resolving_still_wins(
        stack, switch, monkeypatch, race):
    """The start path reads the record, then awaits the registry and the
    resolver. What changes in between is read again when the run is recorded."""
    approved, _other, (port, _) = switch
    world(stack, port)
    record = await stack.approved(port)
    resolve_run = routes._platform.resolve_run

    async def slow_resolve(*args):
        out = await resolve_run(*args)
        if race == "revoke":
            routes.store().revoke_record(record["id"], {"sub": "bob", "roles": ["security"]})
        else:
            routes.store().set_environment_class(
                ENV, "production" if race == "production" else None, "uid-1",
                {"sub": "root", "roles": ["admin"]})
        return out

    monkeypatch.setattr(routes._platform, "resolve_run", slow_resolve)
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403 and "Nothing was started" in res.json()["detail"]
    assert approved.received == [] and routes.store().list_runs() == []
    assert "run_started" not in stack.actions()


async def test_when_the_registry_cannot_be_read_nothing_starts(stack, switch):
    approved, _other, (port, _) = switch
    world(stack, port)
    record = await stack.approved(port)
    stack.registry.down = True
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 502 and "Nothing was started" in res.json()["detail"]
    assert approved.received == [] and routes.store().list_runs() == []


# -- refusals: what the run contains ---------------------------------------------------


@pytest.mark.parametrize("step, status, text", [
    ({"id": "x", "kind": "code", "config": {"language": "python", "code": "result = 1"}},
     400, "'code' node"),
    ({"id": "x", "kind": "relay", "target": "sw"}, 400, "'relay' node"),
    ({"id": "x", "kind": "something_new"}, 400, "'something_new' node"),
    ({"id": "x", "target": "sw", "action": "send_0200", "environment_override": "prod"},
     400, "pinned to environment 'prod'"),
    ({"id": "x", "target": "bus", "action": "publish"}, 400, "'kafka' adapter"),
    ({"id": "x", "target": "db", "action": "query"}, 400, "adapter"),
    ({"id": "x", "target": "nowhere", "action": "send"}, 400, "does not define"),
    ({"id": "x", "target": "psp", "action": "charge"}, 403, "external"),
    ({"id": "x", "target": "fake", "action": "send"}, 400, "mock mode"),
    ({"id": "x", "target": "sw", "action": "send_0200", "config": {"tamper_after_mac": True}},
     403, "does not list that technique"),
])
async def test_a_run_that_holds_what_a_security_run_may_not_starts_nothing(
        stack, switch, step, status, text):
    approved, _other, (port, _) = switch
    world(stack, port, auth_step(), step)
    stack.registry.environments[ENV]["adapters"].update({
        "bus": {"adapter": "kafka", "bootstrap_servers": "127.0.0.1:9092"},
        "db": {"adapter": "db_probe_core", "dsn": "postgresql://127.0.0.1/x"},
        "psp": {"adapter": "http", "base_url": "http://127.0.0.1:9", "external": True},
        "fake": {**tcp_cfg(port), "mock": True},
    })
    record = await stack.approved(port)
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == status and text in res.json()["detail"], res.text
    assert approved.received == [] and routes.store().list_runs() == []


async def test_a_sub_scenario_is_checked_like_the_scenario_that_calls_it(stack, switch):
    approved, _other, (port, _) = switch
    world(stack, port, {"id": "go", "kind": "call", "config": {"scenario_id": "sub"}})
    stack.registry.scenarios["sub"] = scenario(
        "sub", {"id": "x", "kind": "code", "config": {"language": "python", "code": "1"}})
    record = await stack.approved(port)
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 400 and "'code' node" in res.json()["detail"]
    assert approved.received == []


async def test_a_connection_picked_inside_a_sub_scenario_is_held_to_the_record(
    stack, switch, monkeypatch,
):
    """With sub-scenarios wired (ADR-0022 item 23) a step inside one dials the
    connection it picked. The endpoints of a security run are read from the
    wired documents, so that connection is compared with the record too."""
    approved, other, (port, other_port) = switch
    world(stack, port, {"id": "go", "kind": "call", "config": {"scenario_id": "sub"}})
    stack.registry.connections = [{"name": "issuer", **tcp_cfg(other_port), "mode": "client"}]
    stack.registry.scenarios["sub"] = scenario(
        "sub", auth_step(config={"connection": "issuer"}))
    record = await stack.approved(port)

    # off: the pick is not used, the step dials the environment's own adapter
    run_id = (await stack.start(record["id"], "sc-1")).json()["run_id"]
    assert (await stack.finished(run_id))["status"] == "passed"
    assert (len(sent(approved)), other.received) == (1, [])

    monkeypatch.setattr(m, "_WIRE_SUB_SCENARIOS", True)
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403 and f"tcp://127.0.0.1:{other_port}" in res.json()["detail"]
    assert (len(sent(approved)), other.received) == (1, [])  # nothing more was sent

    stack.registry.connections[0]["port"] = port  # the connection is the approved target
    run_id = (await stack.start(record["id"], "sc-1")).json()["run_id"]
    assert (await stack.finished(run_id))["status"] == "passed"
    assert (len(sent(approved)), other.received) == (2, [])


async def test_an_environment_in_mock_mode_starts_nothing(stack, switch):
    _a, _o, (port, _) = switch
    world(stack, port, mode="mock")
    record = await stack.approved(port)
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 400 and "mock mode" in res.json()["detail"]


@pytest.mark.parametrize("extra", [
    {"environment": {"adapters": {}}}, {"environment_name": "prod"},
    {"scenarios": [{"id": "inline", "steps": []}]}, {"fixtures": {"before": ["sc-1"]}},
    {"debug": True}, {"dataset": [{"pan": OTHER_PAN}]}, {"data_table": "cards"},
    {"requires_topology": "net"},
])
async def test_a_security_run_takes_a_record_and_scenario_ids_and_nothing_else(
        stack, switch, extra):
    _a, _o, (port, _) = switch
    world(stack, port)
    record = await stack.approved(port)
    res = await stack.start(record["id"], "sc-1", **extra)
    assert res.status_code == 422
    assert routes.store().list_runs() == []


async def test_a_card_outside_the_test_ranges_is_not_sent_and_stops_the_run(stack, switch):
    approved, _other, (port, _) = switch
    world(stack, port, auth_step(OTHER_PAN, "bad"), auth_step(TEST_PAN, "good"))
    record = await stack.approved(port)
    run_id = (await stack.start(record["id"], "sc-1")).json()["run_id"]
    run = await stack.finished(run_id)
    assert run["status"] == "stopped" and run["stop_reason"] == "card_out_of_range"
    assert sent(approved) == []                 # the good card after it is not sent either
    kept = json.dumps(m.run_store.get(run_id)) + json.dumps(routes.store().audit_rows())
    assert OTHER_PAN not in kept
    stopped = [r for r in routes.store().audit_rows() if r["action"] == "run_stopped"]
    assert [(r["actor"], r["detail"]["reason"]) for r in stopped] == [
        ("system", "card_out_of_range")]


async def test_the_request_limit_of_the_record_stops_the_run(stack, switch):
    approved, _other, (port, _) = switch
    world(stack, port, auth_step(sid="one"), auth_step(sid="two"), auth_step(sid="three"))
    record = await stack.approved(
        port, limits={"max_rps": 50, "max_requests": 2, "max_duration_s": 60})
    run_id = (await stack.start(record["id"], "sc-1")).json()["run_id"]
    run = await stack.finished(run_id)
    assert run["status"] == "stopped" and run["stop_reason"] == "limit"
    assert len(sent(approved)) == 2


# -- refusals: who --------------------------------------------------------------------


async def test_each_act_needs_its_role(stack, switch):
    _a, _o, (port, _) = switch
    world(stack, port)
    for who in (VIEWER, BOB):
        assert (await stack.call("POST", "/security/records", who, stack.draft(port))
                ).status_code == 403
    record = await stack.approved(port)
    draft = (await stack.call("POST", "/security/records", ALICE, stack.draft(port))).json()
    for who in (ALICE, ADMIN, VIEWER):
        assert (await stack.call("POST", f"/security/records/{draft['id']}/approve", who)
                ).status_code == 403
    for who in (VIEWER, BOB):
        assert (await stack.start(record["id"], "sc-1", who=who)).status_code == 403
    assert (await stack.call("POST", "/security/resume", ALICE)).status_code == 403
    assert (await stack.call("POST", f"/security/records/{draft['id']}/revoke", VIEWER)
            ).status_code == 403
    assert routes.store().list_runs() == []


@pytest.mark.parametrize("claims", [
    {"svc": "orchestrator"}, {"svc": "mcp-server"}, {"act": {"sub": "agent:observer"}},
])
async def test_a_service_token_and_an_agents_token_can_do_none_of_it(stack, switch, claims):
    """No model starts traffic or decides: the token of the MCP server and
    an agent's on-behalf-of token carry roles, and are refused anyway."""
    _a, _o, (port, _) = switch
    world(stack, port)
    record = await stack.approved(port)
    draft = (await stack.call("POST", "/security/records", ALICE, stack.draft(port))).json()
    robot = token("robot", "admin", "operator", "security", **claims)
    for method, path, body in (
        ("POST", "/security/records", stack.draft(port)),
        ("POST", f"/security/records/{draft['id']}/approve", None),
        ("POST", f"/security/records/{draft['id']}/revoke", None),
        ("POST", "/security/runs", {"record_id": record["id"], "scenario_ids": ["sc-1"]}),
        ("POST", "/security/stop-all", None),
        ("POST", "/security/resume", None),
        ("PUT", f"/security/environments/{ENV}/classification", {"classification": "test"}),
    ):
        res = await stack.call(method, path, robot, body)
        assert res.status_code == 403 and "person" in res.json()["detail"], (method, path)
    assert routes.store().list_runs() == [] and routes.store().stopped() is None
    # reading stays open to it
    assert (await stack.call("GET", "/security/records", robot)).status_code == 200


async def test_the_static_bearer_can_do_none_of_it(stack, monkeypatch):
    monkeypatch.setenv("API_TOKEN", "static-bearer-of-this-test")
    stack.registry.environment()
    res = await stack.call("POST", "/security/stop-all", "static-bearer-of-this-test")
    assert res.status_code == 403 and "person" in res.json()["detail"]
    res = await stack.classify(who="static-bearer-of-this-test")
    assert res.status_code == 403


async def test_a_token_that_names_no_user_is_refused(stack):
    nobody = token(None, "admin", "operator", "security")
    stack.registry.environment()
    assert (await stack.call("POST", "/security/records", nobody, stack.draft(7001))
            ).status_code == 403
    res = await stack.call("POST", "/security/stop-all", nobody)
    assert res.status_code == 403 and "sub" in res.json()["detail"]


async def test_the_creator_cannot_approve_and_the_approver_cannot_start(stack, switch):
    approved, _other, (port, _) = switch
    world(stack, port)
    await stack.classify()
    draft = (await stack.call("POST", "/security/records", BOTH, stack.draft(port))).json()
    res = await stack.call("POST", f"/security/records/{draft['id']}/approve", BOTH)
    assert res.status_code == 403 and "second person" in res.json()["detail"]
    assert routes.store().get_record(draft["id"])["status"] == "draft"

    record = await stack.approved(port, creator=ALICE, approver=BOTH)
    res = await stack.start(record["id"], "sc-1", who=BOTH)
    assert res.status_code == 403 and "approved a record cannot start" in res.json()["detail"]
    assert approved.received == []


# -- identities that prove nothing: loopback only ------------------------------------


@pytest.fixture
def dev_claims(stack, monkeypatch):
    """No authentication configured, in a dev PAYPROBE_ENV."""
    monkeypatch.setenv("PAYPROBE_ENV", "dev")
    monkeypatch.delenv("AUTH_JWT_SECRET")
    return stack


async def test_with_dev_claims_one_person_may_approve_a_loopback_record(dev_claims, switch):
    stack = dev_claims
    approved, _other, (port, _) = switch
    world(stack, port)
    assert (await stack.call("GET", "/security/state")).json()["untrusted"] == (
        "no authentication is configured")
    record = await stack.approved(port, creator=None, approver=None)
    assert record["created_by"] == record["approved_by"] == "dev" and record["untrusted"] is True
    run_id = (await stack.start(record["id"], "sc-1", who=None)).json()["run_id"]
    assert (await stack.finished(run_id))["status"] == "passed"
    assert len(sent(approved)) == 1
    rows = routes.store().audit_rows()
    assert len(rows) == 4 and all(r["detail"]["dev"] is True for r in rows)
    assert all(r["detail"]["untrusted"] == "no authentication is configured" for r in rows)
    scope = sc.verify_scope(m.RUNS[run_id].env[sc.ENV_KEY])
    assert scope.loopback_only is True


@pytest.mark.parametrize("setup", ["dev_claims", "dev_env", "placeholder"])
async def test_where_identities_prove_nothing_only_loopback_can_be_approved(
        stack, monkeypatch, setup):
    who = BOB
    if setup == "dev_claims":
        monkeypatch.setenv("PAYPROBE_ENV", "dev")
        monkeypatch.delenv("AUTH_JWT_SECRET")
        who = None
    elif setup == "dev_env":
        monkeypatch.setenv("PAYPROBE_ENV", "dev")
    else:
        # the compose placeholder is served only inside a dev PAYPROBE_ENV
        monkeypatch.setenv("PAYPROBE_ENV", "local")
        monkeypatch.setenv("AUTH_JWT_SECRET", orch_auth.INSECURE_DEFAULT_SECRET)
        who = jwt.encode({"sub": "bob", "roles": ["security", "admin", "operator"],
                          "exp": int(time.time()) + 600},
                         orch_auth.INSECURE_DEFAULT_SECRET, algorithm="HS256")
    stack.registry.environment()
    stack.dns["sit-switch.bank.test"] = ["10.20.30.40"]
    admin = who if setup != "dev_env" else ADMIN
    creator = who if setup != "dev_env" else ALICE
    assert (await stack.classify(who=admin)).status_code == 200
    draft = (await stack.call("POST", "/security/records", creator, stack.draft(
        7001, targets=[{"scheme": "tcp", "host": "sit-switch.bank.test", "port": 7001}]))).json()
    res = await stack.call("POST", f"/security/records/{draft['id']}/approve", who)
    assert res.status_code == 403, res.text
    assert "not a loopback address" in res.json()["detail"]
    assert routes.store().get_record(draft["id"])["status"] == "draft"


def test_the_placeholder_secret_makes_identities_untrusted_in_any_environment(monkeypatch):
    monkeypatch.setenv("PAYPROBE_ENV", "production")
    monkeypatch.setenv("AUTH_JWT_SECRET", orch_auth.INSECURE_DEFAULT_SECRET)
    assert routes.untrusted_reason({"sub": "bob"}) == "AUTH_JWT_SECRET is the compose placeholder"
    monkeypatch.setenv("AUTH_JWT_SECRET", SECRET)
    assert routes.untrusted_reason({"sub": "bob"}) is None
    monkeypatch.setenv("PAYPROBE_ENV", "test")
    assert routes.untrusted_reason({"sub": "bob"}) == "PAYPROBE_ENV is a dev value"


async def test_a_record_for_another_host_cannot_be_used_once_identities_are_untrusted(
        stack, monkeypatch):
    stack.dns["sit-switch.bank.test"] = ["10.20.30.40"]
    stack.registry.environment(adapters={"sw": tcp_cfg(7001, host="sit-switch.bank.test")})
    stack.registry.scenarios["sc-1"] = scenario("sc-1", auth_step())
    record = await stack.approved(
        7001, targets=[{"scheme": "tcp", "host": "sit-switch.bank.test", "port": 7001}])
    monkeypatch.setenv("PAYPROBE_ENV", "dev")
    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 403 and "not a loopback address" in res.json()["detail"]
    assert routes.store().list_runs() == []


# -- stop ---------------------------------------------------------------------------


def slow_world(stack: Stack, port: int) -> None:
    """A scenario that sends once, waits half a minute, then sends again."""
    world(stack, port, auth_step(sid="first"),
          {"id": "pause", "kind": "wait", "config": {"ms": 30000}},
          auth_step(sid="second"))
    stack.registry.scenarios["sc-1"]["edges"] = [
        {"source": "first", "target": "pause"}, {"source": "pause", "target": "second"}]


async def _running(run_id: str, responder) -> None:
    for _ in range(200):
        if sent(responder):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"run {run_id} never sent its first request")


async def test_stop_all_stops_every_security_run_and_refuses_new_ones_until_resumed(stack, switch):
    approved, _other, (port, _) = switch
    slow_world(stack, port)
    record = await stack.approved(port)
    run_id = (await stack.start(record["id"], "sc-1")).json()["run_id"]
    await _running(run_id, approved)

    # an ordinary run of the platform is not the module's to stop
    plain = await m._launch_run("plain-run", {"mode": "mock", "adapters": {}}, [
        {**scenario("p", {"id": "a", "kind": "wait", "config": {"ms": 30000}},
                    {"id": "b", "kind": "merge"}),
         "edges": [{"source": "a", "target": "b"}]}], "plain")
    res = await stack.call("POST", "/security/stop-all", VIEWER)     # anyone signed in
    assert res.status_code == 200 and res.json()["stopped"] == [run_id]
    run = await stack.finished(run_id)
    assert run["status"] == "stopped" and run["stop_reason"] == "stop_all"
    assert len(sent(approved)) == 1                # the step after the pause never ran
    assert not plain.task.done()
    plain.task.cancel()

    res = await stack.start(record["id"], "sc-1")
    assert res.status_code == 409 and "stopped by vic" in res.json()["detail"]
    assert (await stack.call("GET", "/security/state", VIEWER)).json()["stopped"]["by"] == "vic"
    assert (await stack.call("POST", "/security/resume", ALICE)).status_code == 403
    assert (await stack.call("POST", "/security/resume", BOB)).status_code == 200
    assert (await stack.call("POST", "/security/resume", BOB)).status_code == 409
    world(stack, port)
    again = (await stack.start(record["id"], "sc-1")).json()["run_id"]
    assert (await stack.finished(again))["status"] == "passed"
    assert [a for a in stack.actions() if a in ("stop_all", "resume")] == ["stop_all", "resume"]


async def test_one_run_is_stopped_by_its_id_and_a_revoked_record_stops_its_runs(stack, switch):
    approved, _other, (port, _) = switch
    slow_world(stack, port)
    record = await stack.approved(port)
    first = (await stack.start(record["id"], "sc-1")).json()["run_id"]
    await _running(first, approved)
    assert (await stack.call("POST", f"/security/runs/{first}/stop", VIEWER)).status_code == 403
    res = await stack.call("POST", f"/security/runs/{first}/stop", ALICE)
    assert res.json()["status"] == "stopped" and res.json()["stop_reason"] == "stopped_by_user"
    assert (await stack.finished(first))["status"] == "stopped"
    assert (await stack.call("POST", "/security/runs/unknown/stop", ALICE)).status_code == 404

    approved.received.clear()
    second = (await stack.start(record["id"], "sc-1")).json()["run_id"]
    await _running(second, approved)
    assert (await stack.call("POST", f"/security/records/{record['id']}/revoke", BOB)
            ).status_code == 200
    run = await stack.finished(second)
    assert run["status"] == "stopped" and run["stop_reason"] == "record_revoked"
    assert routes.store().stopped() is None      # stopping one run sets no latch


async def test_the_cancel_route_of_the_run_api_stops_a_security_run_and_is_audited(stack, switch):
    """POST /runs/{id}/cancel is open to every caller, the MCP server too.
    It can stop a security run. It cannot do so without a row."""
    approved, _other, (port, _) = switch
    slow_world(stack, port)
    record = await stack.approved(port)
    run_id = (await stack.start(record["id"], "sc-1")).json()["run_id"]
    await _running(run_id, approved)
    robot = token("mcp-server", svc="mcp-server")
    res = await stack.call("POST", f"/runs/{run_id}/cancel", robot)
    assert res.status_code == 200 and res.json()["status"] == "cancelling"
    run = await stack.finished(run_id)
    assert run["status"] == "stopped" and run["stop_reason"] == "cancelled"
    assert len(sent(approved)) == 1
    row = routes.store().audit_rows()[0]
    assert (row["action"], row["actor"], row["object"]) == (
        "run_stopped", "mcp-server", f"run:{run_id}")
    scope = m.RUNS[run_id].env[sc.ENV_KEY]
    assert routes.store().stopped() is None and scope["run_id"] == run_id


async def test_a_security_run_cancelled_without_a_caller_is_audited_as_stopped(stack, switch):
    approved, _other, (port, _) = switch
    slow_world(stack, port)
    record = await stack.approved(port)
    run_id = (await stack.start(record["id"], "sc-1")).json()["run_id"]
    await _running(run_id, approved)
    m.RUNS[run_id].task.cancel()       # another replica, a shutdown
    run = await stack.finished(run_id)
    assert run["status"] == "stopped" and run["stop_reason"] == "cancelled"
    row = routes.store().audit_rows()[0]
    assert (row["action"], row["actor"]) == ("run_stopped", "system")


async def test_a_stop_all_that_lands_before_the_task_begins_keeps_it_from_connecting(
        stack, switch):
    approved, _other, (port, _) = switch
    world(stack, port)
    record = await stack.approved(port)
    env, scs, label = await m._security_resolve_run(
        {"adapters": {"sw": tcp_cfg(port)}}, ENV, ["sc-1"], None)
    scope = sc.sign_scope(resolve.scope_document("late-run", record, "alice", False))
    env[sc.ENV_KEY] = scope
    routes.store().add_run("late-run", "scenarios", record, {"sub": "alice"},
                           scope_hash=sc.content_hash(scope))
    routes.store().stop_all({"sub": "vic"})
    rec = await m._launch_run("late-run", env, scs, label, security=True)
    await asyncio.wait([rec.task], timeout=10)
    assert rec.status == "error" and "stopped" in rec.summary["error"]
    assert approved.received == [] and approved._conns == set()


# -- attack options and scopes outside a security run ----------------------------------

TAMPER = {"id": "t", "target": "switch", "action": "send_0200",
          "config": {"tamper_after_mac": True}}


async def _raises_400(coro, text: str = "attack option") -> None:
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        await coro
    assert exc.value.status_code == 400 and text in exc.value.detail, exc.value.detail


async def test_a_run_a_load_run_and_a_schedule_refuse_an_attack_option(stack):
    bad = scenario("bad", TAMPER)
    stack.registry.scenarios["bad"] = bad
    await _raises_400(m._resolve_run(m.CreateRunRequest(
        environment={"mode": "mock", "adapters": {}}, scenarios=[bad])))
    await _raises_400(m._resolve_run(m.CreateRunRequest(
        environment={"mode": "mock", "adapters": {}}, scenario_ids=["bad"])))
    await _raises_400(m._resolve_load_mix(m.LoadRunRequest(
        environment={"mode": "mock", "adapters": {}}, scenarios=[bad])))
    await _raises_400(m._resolve_load_mix(m.LoadRunRequest(
        environment={"mode": "mock", "adapters": {}},
        mix=[{"scenario": bad, "weight": 1}])))
    await _raises_400(m.create_schedule(m.ScheduleDraft(
        label="nightly", interval_sec=60, request={"scenarios": [bad]})))
    await _raises_400(m.create_schedule(m.ScheduleDraft(
        label="nightly", kind="load", interval_sec=60,
        request={"mix": [{"scenario": bad, "weight": 1}]})))
    # a sub-scenario is read too
    stack.registry.scenarios["outer"] = scenario(
        "outer", {"id": "go", "kind": "call", "config": {"scenario_id": "bad"}})
    await _raises_400(m._resolve_run(m.CreateRunRequest(
        environment={"mode": "mock", "adapters": {}}, scenario_ids=["outer"])))


async def test_the_other_entry_points_refuse_an_attack_option(stack):
    flow = {"id": "issuer", "name": "issuer", "nodes": [
        {"id": "in", "kind": "trigger"}, {**TAMPER, "kind": "action"}]}
    await _raises_400(m.execute_node(m.ExecuteNodeRequest(node=TAMPER)))
    await _raises_400(m._start_responder("sim-1", "sim", {
        "protocol": "iso8583", "tamper_after_mac": True}))
    await _raises_400(m._prepare_flow_launch("issuer", flow, None))
    await _raises_400(m.create_flow_debug_run(m.FlowDebugRunRequest(flow=flow)))
    await _raises_400(m._playground_fire(m.PlaygroundExecuteRequest(
        target={"kind": "connection", "name": "sw"}, action="send_0200",
        payload={"tamper_after_mac": True}), "alice"))
    assert "sim-1" not in m.SIMULATORS


async def test_a_network_that_holds_an_attack_option_does_not_start(stack, monkeypatch):
    net = {"id": "net-1", "name": "acquiring", "nodes": [
        {"id": "issuer", "kind": "participant", "config": {"flow_id": "issuer"}},
        {"id": "init", "kind": "scenario", "config": {"tamper_after_mac": True}}]}
    started: list[str] = []

    async def registry(url: str):
        if url.endswith("/network-flows/net-1"):
            return net
        if url.endswith("/network-flows/net-1/plan"):
            return {"order": [], "instances": []}
        raise AssertionError(f"nothing else may be read before the refusal: {url}")

    async def launch(*args, **kwargs):
        started.append("participant")

    monkeypatch.setattr(m, "_http_get_json", registry)
    monkeypatch.setattr(m, "_launch_participant", launch)
    await _raises_400(m.start_network_flow("net-1"))
    assert started == [] and m.TOPOLOGY_RUNS == {} or all(
        r.get("topology_id") != "net-1" for r in m.TOPOLOGY_RUNS.values())


async def test_the_store_is_opened_at_start_when_the_module_is_on(stack, monkeypatch):
    monkeypatch.setenv("SECURITY_DB", ":memory:")
    monkeypatch.setattr(routes, "_store", None)
    await m._open_security_store()
    assert routes._store is not None
    monkeypatch.setattr(routes, "_store", None)
    monkeypatch.setenv("PAYPROBE_SECURITY_MODULE", "0")
    await m._open_security_store()
    assert routes._store is None


async def test_no_entry_point_accepts_an_environment_that_carries_a_scope(stack, switch):
    _a, _o, (port, _) = switch
    world(stack, port)
    record = await stack.approved(port)
    scope = sc.sign_scope(resolve.scope_document("stolen", record, "alice", False))
    env = {"adapters": {"sw": tcp_cfg(port)}, sc.ENV_KEY: scope}
    text = "security scope is made by POST /security/runs"
    await _raises_400(m._resolve_run(m.CreateRunRequest(
        environment=env, scenarios=[scenario("s", auth_step())])), text)
    await _raises_400(m._resolve_load_mix(m.LoadRunRequest(
        environment=env, mix=[{"scenario": scenario("s", auth_step()), "weight": 1}])), text)
    await _raises_400(m.create_schedule(m.ScheduleDraft(
        label="n", interval_sec=60, request={"environment": env})), text)
    await _raises_400(m.execute_node(m.ExecuteNodeRequest(node=auth_step(), environment=env)),
                      text)
    # and one saved into the registry is refused when it is read
    stack.registry.environment("poisoned", **{sc.ENV_KEY: scope})
    await _raises_400(m._resolve_run(m.CreateRunRequest(
        environment_name="poisoned", scenarios=[scenario("s", auth_step())])), text)


# -- findings, the gate, and the certify fold (ADR-0021 phase 2) ---------------


def _open_finding(check="mac_tamper", case="verify", env=ENV, run="run-x"):
    return routes.store().record_finding(
        run_id=run, record_id="rec-x", environment=env, check=check, case=case,
        severity="critical", title="MAC not verified", detail={"host": "sw"},
        fix="verify the MAC", target="tcp://127.0.0.1:9000")


async def test_findings_surface_worst_first_with_a_gate(stack):
    _open_finding("mac_tamper", "verify")
    _open_finding("data_leak", "echo")  # high
    res = await stack.call("GET", "/security/findings", VIEWER)
    assert res.status_code == 200, res.text
    body = res.json()
    assert [f["check"] for f in body["findings"]] == ["mac_tamper", "data_leak"]  # critical first
    assert body["gate"]["verdict"] == "NO_GO"
    assert body["counts"]["open"] == 2
    cat = (await stack.call("GET", "/security/checks", VIEWER)).json()["checks"]
    assert {c["id"] for c in cat if c["built"]} == {
        "mac_tamper", "webhook_forgery", "cross_tenant", "data_leak"}


async def test_an_open_finding_can_be_accepted_and_the_gate_clears(stack):
    f = _open_finding()
    fid = f["id"]
    # a reason and an until are required
    bad = await stack.call("POST", f"/security/findings/{fid}/accept", BOB, {"reason": "x"})
    assert bad.status_code == 400
    future = resolve.iso(datetime.now(timezone.utc) + timedelta(days=30))
    ok = await stack.call("POST", f"/security/findings/{fid}/accept", BOB,
                          {"reason": "compensating control in place", "until": future})
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "accepted"
    gate = (await stack.call("GET", "/security/findings", VIEWER)).json()["gate"]
    assert gate["verdict"] == "GO"  # a live acceptance does not block
    # only a security-role holder may accept
    assert (await stack.call("POST", f"/security/findings/{fid}/accept", ALICE,
                             {"reason": "r", "until": future})).status_code == 403


async def test_certify_folds_open_security_findings(stack):
    _open_finding()
    base = {"verdict": "GO", "gates": [{"id": "x", "ok": True}], "blocking": []}
    folded = m._fold_security_gate(dict(base), ENV)
    assert folded["verdict"] == "NO_GO"
    assert "security:findings" in folded["blocking"]
    assert folded["security"]["open"] == 1
    # a different environment with no findings is untouched
    assert m._fold_security_gate(dict(base), "other-env") == base


async def test_certify_fold_is_a_no_op_when_the_module_is_off(stack, monkeypatch):
    _open_finding()
    monkeypatch.setenv("PAYPROBE_SECURITY_MODULE", "0")
    base = {"verdict": "GO", "gates": [], "blocking": []}
    assert m._fold_security_gate(dict(base), ENV) == base


#: AES-CMAC test key on DE 128 (RFC 4493 vector; never a real key).
_CMAC_KEY = "2B7E151628AED2A6ABF7158809CF4F3C"


async def test_a_mac_tamper_run_opens_a_finding_end_to_end(stack):
    """The full stitch: a security run tampers the MAC, an application that only
    warns approves, run_ended derives a finding, and it surfaces on the API."""
    mac = {"field": 128, "algorithm": "aes_cmac", "key": _CMAC_KEY, "on_failure": "warn"}
    responder = TcpResponder({
        "protocol": "iso8583",
        "default": {"echo": ["11", "37"], "set": {"39": "00"}},
        "validate": {"on_error": {"39": "30"}},
        "mac": mac,
    })
    port = await responder.start()
    try:
        stack.registry.environment(adapters={"sw": tcp_cfg(port, mac=dict(mac, on_failure="reject"))})
        stack.registry.scenarios["mac"] = scenario("mac", {
            "id": "auth", "target": "sw", "action": "send_0200",
            "payload": {"pan": TEST_PAN, "amount": 100},
            "tamper_after_mac": True,
            "check": {"id": "mac_tamper", "case": "de128"},
            "assertions": [{"field": "response_code", "operator": "ne", "expected": "00"}],
        })
        record = await stack.approved(port, techniques=["mac_tamper"])
        run_id = (await stack.start(record["id"], "mac")).json()["run_id"]
        await stack.finished(run_id)
    finally:
        await responder.stop()
    findings = (await stack.call("GET", "/security/findings", VIEWER)).json()
    assert [f["check"] for f in findings["findings"]] == ["mac_tamper"]
    assert findings["findings"][0]["status"] == "open"
    assert findings["gate"]["verdict"] == "NO_GO"
    assert TEST_PAN not in json.dumps(findings)
