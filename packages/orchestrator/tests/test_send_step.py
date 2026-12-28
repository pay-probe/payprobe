"""ADR-0022 phase 3, Decision 26: ``POST /playground/send-step``.

Send runs one action step of a scenario draft now, built the way a run
builds it, and keeps no run record. The registry is a fake
``_http_get_json`` / ``_http_post_json``; the target is a real
``TcpResponder`` on an ephemeral port, so the step goes through the real
build, the real step runner and the real TCP adapter.
"""
import copy
import os

os.environ["DISABLE_SCHEDULER"] = "1"

import httpx  # noqa: E402
import pytest  # noqa: E402

import orchestrator.api.main as m  # noqa: E402
from orchestrator.api.run_store import RunStore  # noqa: E402

PAN = "4000001234567890"
SECRET = "tok-live-7f3a91c2"


def _connections(port: int) -> list[dict]:
    quiet = {"sign_on": {"enabled": False}, "reconnect": {"enabled": False},
             "connect_timeout_sec": 2, "response_timeout_sec": 2}
    return [
        # base address is wrong on purpose: only the "staging" values reach the host
        {"name": "sw_auth", "adapter": "tcp", "protocol": "iso8583", "host": "203.0.113.9",
         "port": 1, "service": "switch", "default": True, **quiet,
         "environment_overrides": {"staging": {"host": "127.0.0.1", "port": port}}},
        {"name": "sw_dead", "adapter": "tcp", "protocol": "iso8583", "host": "127.0.0.1",
         "port": 1, "service": "switch", **quiet},
        {"name": "iss_a", "adapter": "tcp", "protocol": "iso8583", "host": "127.0.0.1",
         "port": port, "service": "issuer-a", **quiet},
    ]


GROUPS = [{"id": "grp-issuers", "name": "issuers", "members": [{"connection": "iss_a"}]}]
ENVIRONMENTS = {
    "staging": {"name": "staging", "mode": "real", "adapters": {}},
    "sandbox": {"name": "sandbox", "mode": "mock", "adapters": {}},
}


def _http_error(url: str, status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", url)
    return httpx.HTTPStatusError(
        f"HTTP {status}", request=request, response=httpx.Response(status, request=request))


@pytest.fixture()
async def responder():
    from worker.adapters.tcp.responder import TcpResponder

    r = TcpResponder({
        "protocol": "iso8583",
        "default": {"echo": ["2", "11"], "set": {"39": "00", "38": "AUTH01"}},
    })
    port = await r.start()
    yield r, port
    await r.stop()


@pytest.fixture()
def registry(monkeypatch, responder):
    """A scenario-service holding the fixtures above. ``state['variables']``
    is what ``POST /variables/resolve`` merges under the draft's own."""
    _r, port = responder
    conns = {c["name"]: c for c in _connections(port)}
    state = {"variables": {}, "secret_names": [], "resolve_calls": []}

    async def fake_get(url):
        path = url.split("://", 1)[-1].split("/", 1)[-1].split("?", 1)[0]
        parts = path.split("/")
        if path == "connections":
            return copy.deepcopy(list(conns.values()))
        if path == "participant-groups":
            return copy.deepcopy(GROUPS)
        if parts[0] == "connections" and len(parts) == 2 and parts[1] in conns:
            return copy.deepcopy(conns[parts[1]])
        if parts[0] == "environments" and len(parts) == 2 and parts[1] in ENVIRONMENTS:
            return copy.deepcopy(ENVIRONMENTS[parts[1]])
        if parts[0] == "scenarios" and parts[-1] == "variables":
            return {"effective": {}, "secret_values": [], "set_ids": ["set-1"]}
        raise _http_error(url, 404)

    async def fake_post(url, body):
        assert url.endswith("/variables/resolve"), url
        state["resolve_calls"].append(body)
        effective = {**state["variables"], **(body.get("variables") or {})}
        names = [*state["secret_names"], *(body.get("secret_vars") or [])]
        return {"effective": effective,
                "secret_values": [str(effective[n]) for n in names if effective.get(n)]}

    monkeypatch.setattr(m, "_http_get_json", fake_get)
    monkeypatch.setattr(m, "_http_post_json", fake_post)
    monkeypatch.setattr(m, "run_store", RunStore(":memory:"))
    m.playground_history._rings.clear()
    m.playground_history._seq = 0
    m.PLAYGROUND_HITS.clear()
    return state


@pytest.fixture()
async def aclient():
    """In-loop ASGI client: the responder lives on the same event loop."""
    transport = httpx.ASGITransport(app=m.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _draft(connection: str | None = "sw_auth", *, payload: dict | None = None,
           assertions: list | None = None, **scenario) -> dict:
    step = {
        "id": "s1", "kind": "action", "target": "tcp_iso8583", "action": "send_message",
        "payload": payload or {"mti": "0200", "values": {"2": PAN, "4": "000000001000"}},
        "assertions": assertions if assertions is not None else [
            {"field": "response_code", "operator": "eq", "expected": "00"}],
        "config": {"connection": connection} if connection else {},
    }
    return {"name": "Authorise 10.00", "project_id": "prj-default", "steps": [step], **scenario}


def _history() -> list[dict]:
    """Every row of the Playground history, whoever the test client is."""
    return [row for user in list(m.playground_history._rings)
            for row in m.playground_history.rows(user)]


async def _send(aclient, draft: dict, environment: str = "staging", step_id: str = "s1"):
    return await aclient.post("/playground/send-step", json={
        "scenario": draft, "step_id": step_id, "environment_name": environment})


# -- the build is the run's -------------------------------------------------------------


async def test_send_reaches_the_connection_under_the_named_environment(aclient, registry):
    resp = await _send(aclient, _draft())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["status"] == "passed", body
    assert body["mode"] == "real" and body["environment"] == "staging"
    assert (body["target"], body["action"]) == ("tcp_iso8583", "send_message")
    assert body["connection"] == "sw_auth" and body["group"] is False
    assert body["services"] == ["switch"]
    assert body["response"]["response_code"] == "00"
    assert [(a["field"], a["passed"]) for a in body["assertions"]] == [("response_code", True)]


async def test_a_step_with_no_pick_goes_to_the_default_of_its_type(aclient, registry):
    body = (await _send(aclient, _draft(connection=None))).json()
    assert body["ok"] is True, body
    assert body["connection"] == "sw_auth" and body["services"] == ["switch"]


async def test_a_group_pick_reaches_a_member(aclient, registry):
    body = (await _send(aclient, _draft(connection="issuers"))).json()
    assert body["ok"] is True, body
    assert body["connection"] == "issuers" and body["group"] is True
    assert body["services"] == ["issuer-a"]


async def test_a_failed_check_is_a_result_with_each_check(aclient, registry):
    body = (await _send(aclient, _draft(assertions=[
        {"field": "response_code", "operator": "eq", "expected": "00"},
        {"field": "response_code", "operator": "eq", "expected": "05"},
    ]))).json()
    assert body["ok"] is False and body["status"] == "failed"
    assert [a["passed"] for a in body["assertions"]] == [True, False]
    assert body["assertions"][1]["actual"] == "00"


async def test_an_unreachable_target_is_a_result_not_an_http_error(aclient, registry):
    resp = await _send(aclient, _draft(connection="sw_dead"))
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False and body["status"] == "error" and body["error"]
    assert body["connection"] == "sw_dead" and body["response"] is None


# -- it is not a run --------------------------------------------------------------------


async def test_send_keeps_no_run_record_and_files_nothing_on_the_board(aclient, registry):
    runs_before = dict(m.RUNS)
    body = (await _send(aclient, _draft())).json()
    assert body["ok"] is True
    assert m.RUNS == runs_before
    assert m.run_store.list() == []
    assert m.run_store.service_status() == []
    # the board route agrees
    assert (await aclient.get("/services/status")).json() == []


async def test_a_mock_environment_is_answered_by_the_mock_adapter(aclient, registry, monkeypatch):
    """``sw_dead`` points at a closed port: under a mock environment the step
    still answers, because nothing is dialled."""
    from worker.adapters.tcp.adapter import TcpAdapter

    async def never(self):  # noqa: ANN001
        raise AssertionError("a mock environment dialled a TCP target")

    monkeypatch.setattr(TcpAdapter, "connect", never)
    body = (await _send(aclient, _draft(connection="sw_dead", assertions=[]), "sandbox")).json()
    assert body["mode"] == "mock" and body["status"] in ("passed", "failed"), body
    assert body["error"] is None
    assert body["history_seq"] is None
    assert _history() == []


async def test_a_real_send_is_in_the_playground_history_by_reference(aclient, registry, responder):
    _r, port = responder
    body = (await _send(aclient, _draft())).json()
    assert body["history_seq"] == 1
    row = _history()[0]
    assert row["target"] == {"kind": "connection", "id": "sw_auth", "environment": "staging",
                             "adapter": "tcp", "host": "127.0.0.1", "port": port,
                             "base_url": None}
    assert row["action"] == "send_message" and row["label"] == "Authorise 10.00"
    assert PAN not in str(row)
    # fired again from the history: the same connection, the same environment
    again = (await aclient.post("/playground/history/1/refire")).json()
    assert again["ok"] is True and again["target"]["id"] == "sw_auth"


# -- ${...}: resolved like a run, refused when only a run can know ----------------------


async def test_variables_of_every_scope_resolve_and_a_secret_is_masked(
        aclient, registry, monkeypatch):
    registry["variables"] = {"merchant": "MERCH0000000001", "token": SECRET}
    registry["secret_names"] = ["token"]
    sent: list[dict] = []
    real = m.WorkerEngine._execute_step

    async def spy(self, target, action, payload, assertions):  # noqa: ANN001
        sent.append(payload)
        return await real(self, target, action, payload, assertions)

    monkeypatch.setattr(m.WorkerEngine, "_execute_step", spy)
    draft = _draft(
        payload={"mti": "0200", "values": {
            "2": PAN, "4": "${vars.amount}", "42": "${vars.merchant}", "48": "${vars.token}"}},
        assertions=[{"field": "fields.2", "operator": "eq", "expected": "${request.values.2}"}],
        variables={"amount": "000000002500"},
    )
    resp = await _send(aclient, draft)
    body = resp.json()
    assert body["ok"] is True, body
    # the target got the live values: the draft's own, the project's and the secret
    values = sent[0]["values"]
    assert (values["4"], values["42"], values["48"]) == ("000000002500", "MERCH0000000001", SECRET)
    # the echo holds neither the secret nor a whole card number
    assert SECRET not in resp.text and PAN not in resp.text
    assert body["request"]["values"]["48"] == "***"
    assert body["request"]["values"]["2"] == "400000******7890"
    # an assertion value is redacted by the field it was read from
    check = body["assertions"][0]
    assert check["passed"] is True
    assert check["expected"] == check["actual"] == "400000******7890"
    # the draft's own variables and its project went to the one merge
    call = registry["resolve_calls"][-1]
    assert call["project_id"] == "prj-default" and call["variables"] == {"amount": "000000002500"}
    # nothing kept in the history shows the secret either
    assert SECRET not in str(_history())


async def test_a_saved_draft_resolves_with_the_sets_it_belongs_to(aclient, registry):
    body = (await _send(aclient, _draft(id="sc-42"))).json()
    assert body["ok"] is True, body
    assert registry["resolve_calls"][-1]["set_ids"] == ["set-1"]


async def test_a_reference_only_a_run_knows_is_refused_and_nothing_is_sent(
        aclient, registry, monkeypatch):
    async def never(self, *a, **k):  # noqa: ANN001, ANN002, ANN003
        raise AssertionError("something was sent")

    monkeypatch.setattr(m.WorkerEngine, "_execute_step", never)
    in_payload = _draft(payload={"mti": "0400", "values": {"37": "${auth.response.fields.37}"}})
    resp = await _send(aclient, in_payload)
    assert resp.status_code == 400
    assert "payload.values.37 = ${auth.response.fields.37}" in resp.json()["detail"]
    in_check = _draft(assertions=[
        {"field": "fields.38", "operator": "eq", "expected": "${auth.response.fields.38}"}])
    resp = await _send(aclient, in_check)
    assert resp.status_code == 400 and "assertions[0].expected" in resp.json()["detail"]
    assert _history() == []


async def test_the_refusal_names_the_reference_and_none_of_the_text_beside_it(
        aclient, registry):
    """The 400 goes into an error message. A field can hold a secret variable
    or a whole card number beside the reference that cannot be resolved:
    neither is repeated (invariant #8)."""
    draft = _draft(
        payload={"mti": "0200", "values": {
            "2": PAN, "48": "${vars.KEY} " + PAN + " ${auth.response.fields.37}"}},
        variables={"KEY": "s3cr3t-value-123"}, secret_vars=["KEY"])
    resp = await _send(aclient, draft)
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "payload.values.48 = ${auth.response.fields.37}" in detail
    assert "s3cr3t-value-123" not in detail
    assert PAN not in detail
    assert "${vars.KEY}" not in detail  # it resolves: only the unknown one is named
    assert _history() == []


# -- refusals ---------------------------------------------------------------------------


async def test_the_environment_is_named_and_the_step_is_an_action(aclient, registry):
    assert (await _send(aclient, _draft(), environment=" ")).status_code == 400
    assert (await _send(aclient, _draft(), environment="nowhere")).status_code == 400
    assert (await _send(aclient, _draft(), step_id="ghost")).status_code == 404
    draft = _draft()
    draft["steps"].append({"id": "w1", "kind": "wait", "config": {"ms": 5}})
    assert (await _send(aclient, draft, step_id="w1")).status_code == 400
    # an environment is named, never inlined: the model takes no such key
    resp = await aclient.post("/playground/send-step", json={
        "scenario": _draft(), "step_id": "s1", "environment": {"mode": "real"}})
    assert resp.status_code == 422


async def test_one_step_of_a_longer_draft_is_sent_alone(aclient, registry, monkeypatch):
    calls: list[str] = []
    real = m.WorkerEngine._execute_step

    async def spy(self, target, action, payload, assertions):  # noqa: ANN001
        calls.append(action)
        return await real(self, target, action, payload, assertions)

    monkeypatch.setattr(m.WorkerEngine, "_execute_step", spy)
    draft = _draft()
    draft["steps"].append({
        "id": "s2", "kind": "action", "target": "tcp_iso8583", "action": "send_0400",
        "payload": {"values": {"37": "${s1.response.fields.37}"}}, "config": {}})
    draft["edges"] = [{"source": "s1", "target": "s2"}]
    body = (await _send(aclient, draft)).json()
    assert body["ok"] is True and calls == ["send_message"]


async def test_an_attack_option_is_refused_as_on_every_ordinary_entry_point(aclient, registry):
    from payprobe_common import security_scope

    option = sorted(security_scope.ATTACK_OPTIONS)[0]
    draft = _draft()
    draft["steps"][0]["config"][option] = True
    resp = await _send(aclient, draft)
    assert resp.status_code == 400 and "attack option" in resp.json()["detail"]


# -- an http action with ``query`` (ADR-0022 Decision 37) -------------------------------


@pytest.fixture()
async def http_target():
    """A loopback HTTP server that keeps each request line and body."""
    import asyncio
    import json

    seen: list[tuple[str, str]] = []

    async def handle(reader, writer):
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        length = 0
        for line in head.split("\r\n")[1:]:
            name, _, value = line.partition(":")
            if name.strip().lower() == "content-length":
                length = int(value.strip())
        body = (await reader.readexactly(length)).decode() if length else ""
        seen.append((head.split("\r\n", 1)[0], body))
        out = json.dumps({"found": True}).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                     b"Connection: close\r\nContent-Length: %d\r\n\r\n" % len(out) + out)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    yield seen, server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()


async def test_a_value_sent_as_a_query_parameter_is_kept_nowhere_in_clear(
        aclient, registry, http_target, monkeypatch, caplog):
    """A contract makes query parameters routine. Their values travel in the
    URL, where no field name protects them: the echo, the history and the
    log lines must still hold no card number, CVV or secret (invariant 8)."""
    import logging

    seen, port = http_target
    cvv, key = "837", "sk-canary-51f0a2"
    conn = {"name": "cards_api", "adapter": "http", "base_url": f"http://127.0.0.1:{port}/v1",
            "service": "cards", "actions": {"findCard": {
                "method": "GET", "path": "/cards/${request.id}",
                "query": ["pan", "cvv", "api_key", "expand"], "body_omit": ["id"]}}}
    inner = m._http_get_json

    async def fake_get(url):
        path = url.split("://", 1)[-1].split("/", 1)[-1].split("?", 1)[0]
        if path == "connections":
            return [*await inner(url), copy.deepcopy(conn)]
        if path == "connections/cards_api":
            return copy.deepcopy(conn)
        return await inner(url)

    monkeypatch.setattr(m, "_http_get_json", fake_get)
    draft = _draft("cards_api", payload={"id": "c-9", "pan": PAN, "cvv": cvv, "api_key": key,
                                         "expand": "limits"},
                   assertions=[{"field": "status_code", "operator": "eq", "expected": 200}])
    draft["steps"][0].update(target="http", action="findCard")
    with caplog.at_level(logging.DEBUG):
        resp = await _send(aclient, draft)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["connection"] == "cards_api", body
    # the values did travel, in the URL and not in a body
    line, sent_body = seen[0]
    assert line.startswith("GET /v1/cards/c-9?") and sent_body == ""
    for pair in (f"pan={PAN}", f"cvv={cvv}", f"api_key={key}", "expand=limits"):
        assert pair in line
    # and they are kept nowhere
    kept = resp.text + str(_history()) + caplog.text
    for value in (PAN, key, f"cvv={cvv}", f'"cvv": "{cvv}"', f"'cvv': '{cvv}'"):
        assert value not in kept, value
    # the answer shows what was sent in the URL, redacted by parameter name
    assert body["request"]["url"].endswith("/v1/cards/c-9")
    assert body["request"]["query"] == {
        "pan": "400000******7890", "cvv": "[removed:cvv]",
        "api_key": "*" * len(key), "expand": "limits"}
