"""POST /connections/claim-check (ADR-0017 decision 6) and the payShield NC
detail of POST /connections/test (decision 7).

The claim check is read-only: it never binds the port it checks and never
subscribes. Running pieces are planted in ``PARTICIPANTS`` / ``SIMULATORS`` the
way a started network or simulator leaves them.
"""
import asyncio
import socket
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from orchestrator.api import main as m
from worker.adapters.hsm.payshield import PayShieldSimulator
from worker.adapters.nats.responder import NatsResponder


def _check(config: dict) -> dict:
    with TestClient(m.app) as c:
        r = c.post("/connections/claim-check", json={"config": config})
    assert r.status_code == 200, r.text
    return r.json()


def _row(body: dict, check: str) -> dict:
    return next(c for c in body["checks"] if c["check"] == check)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _listener(port: int, host: str = "0.0.0.0") -> SimpleNamespace:
    """What a started TCP participant / simulator looks like to the check."""
    return SimpleNamespace(port=port, config={"host": host})


def _nats(subjects, queue_group="", server="nats://broker:4222") -> NatsResponder:
    """A NATS responder as a started network leaves it (never connected here)."""
    r = NatsResponder.__new__(NatsResponder)
    r.config = {"servers": [server], "subjects": subjects, "queue_group": queue_group}
    r.subjects = list(subjects)
    r.queue_group = queue_group
    return r


# -- refusals ------------------------------------------------------------------


def test_outbound_connection_is_refused_with_the_right_tool_named():
    body = _check({"adapter": "tcp", "mode": "outbound", "port": 9000})
    assert body["ok"] is False and body["checks"] == []
    assert "/connections/test" in body["error"]


def test_adapter_without_a_claim_is_refused():
    body = _check({"adapter": "http", "mode": "inbound"})
    assert body["ok"] is False and "'http'" in body["error"]


# -- TCP listen port -----------------------------------------------------------


def test_free_port_passes_every_row():
    port = _free_port()
    body = _check({"adapter": "tcp", "mode": "inbound", "host": "0.0.0.0", "port": port})
    assert body["ok"] is True
    assert [c["check"] for c in body["checks"]] == [
        "bind host", "held by PayProbe", "free on this host"]
    assert all(c["level"] == "ok" for c in body["checks"])


def test_port_held_by_a_running_participant(monkeypatch):
    port = _free_port()
    monkeypatch.setitem(m.PARTICIPANTS, "acq-1", _listener(port))
    body = _check({"adapter": "tcp", "mode": "inbound", "port": port})
    assert body["ok"] is False
    row = _row(body, "held by PayProbe")
    assert row["level"] == "error" and "participant 'acq-1'" in row["detail"]
    # a PayProbe holder is named; the loopback probe is skipped
    assert not any(c["check"] == "free on this host" for c in body["checks"])


def test_port_held_by_a_running_simulator(monkeypatch):
    port = _free_port()
    monkeypatch.setitem(m.SIMULATORS, "issuer-sim", _listener(port, "127.0.0.1"))
    body = _check({"adapter": "tcp", "mode": "inbound", "host": "localhost", "port": port})
    assert body["ok"] is False
    assert "simulator 'issuer-sim'" in _row(body, "held by PayProbe")["detail"]


def test_same_port_on_two_distinct_specific_hosts_does_not_collide(monkeypatch):
    port = _free_port()
    monkeypatch.setitem(m.PARTICIPANTS, "elsewhere", _listener(port, "10.9.9.9"))
    body = _check({"adapter": "tcp", "mode": "inbound", "host": "127.0.0.1", "port": port})
    assert _row(body, "held by PayProbe")["ok"] is True


async def test_port_taken_by_another_process():
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        body = await m.claim_check(m.ClaimCheckRequest(
            config={"adapter": "tcp", "mode": "inbound", "port": port}))
        assert body["ok"] is False
        row = _row(body, "free on this host")
        assert row["level"] == "error" and "outside PayProbe" in row["detail"]
    finally:
        server.close()
        await server.wait_closed()


async def test_local_holder_is_a_warning_when_the_fleet_hosts_listeners(monkeypatch):
    """With fleet hosting live the listener binds on a flow host, not here."""
    monkeypatch.setenv("NETWORK_FLEET", "1")

    async def _available():
        return True

    monkeypatch.setattr(m.flow_fleet, "available", _available)
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        body = await m.claim_check(m.ClaimCheckRequest(
            config={"adapter": "tcp", "mode": "inbound", "port": port}))
        row = _row(body, "free on this host")
        assert row["level"] == "warn" and "flow host" in row["detail"]
        assert body["ok"] is True
    finally:
        server.close()
        await server.wait_closed()


def test_port_zero_cannot_collide():
    body = _check({"adapter": "tcp", "mode": "inbound", "port": 0})
    assert body["ok"] is True
    assert "picked when the listener starts" in _row(body, "listen port")["detail"]


def test_bind_host_that_is_not_local_is_an_error():
    # TEST-NET-1 (RFC 5737): never assigned to a local interface
    body = _check({"adapter": "tcp", "mode": "inbound", "host": "192.0.2.10",
                   "port": _free_port()})
    row = _row(body, "bind host")
    assert row["level"] == "error" and "not an address" in row["detail"]
    assert body["ok"] is False


def test_fleet_advertisement_on_the_port_is_a_warning(monkeypatch):
    port = _free_port()
    monkeypatch.setattr(m.flow_fleet, "snapshots", lambda: {
        "run-1": [{"instance_id": "acq#0", "host": "10.0.0.7", "port": port}]})
    body = _check({"adapter": "tcp", "mode": "inbound", "port": port})
    row = _row(body, "fleet")
    assert row["level"] == "warn" and "acq#0" in row["detail"]
    assert body["ok"] is True  # a warning does not fail the check


# -- NATS subjects -------------------------------------------------------------

NATS_IN = {"adapter": "nats", "mode": "inbound", "servers": ["nats://broker:4222"],
           "subjects": ["auth.req"]}


def test_nats_free_subject_passes():
    body = _check(NATS_IN)
    assert body["ok"] is True
    assert _row(body, "subject auth.req")["level"] == "ok"


def test_nats_same_subject_without_queue_groups_is_the_planner_409(monkeypatch):
    monkeypatch.setitem(m.PARTICIPANTS, "issuer", _nats(["auth.req"]))
    body = _check(NATS_IN)
    assert body["ok"] is False
    row = _row(body, "subject auth.req")
    assert row["level"] == "error" and "409" in row["detail"]


def test_nats_shared_queue_group_is_fan_out(monkeypatch):
    monkeypatch.setitem(m.PARTICIPANTS, "issuer", _nats(["auth.req"], "issuers"))
    body = _check({**NATS_IN, "queue_group": "issuers"})
    assert body["ok"] is True
    assert "split" in _row(body, "subject auth.req")["detail"]


def test_nats_one_side_without_a_queue_group_is_a_warning(monkeypatch):
    monkeypatch.setitem(m.SIMULATORS, "sim", _nats(["auth.req"], "issuers"))
    body = _check(NATS_IN)
    row = _row(body, "subject auth.req")
    assert row["level"] == "warn" and "two answers" in row["detail"]
    assert body["ok"] is True


def test_nats_other_server_does_not_collide(monkeypatch):
    monkeypatch.setitem(m.PARTICIPANTS, "issuer",
                        _nats(["auth.req"], server="nats://other:4222"))
    assert _check(NATS_IN)["ok"] is True


def test_nats_without_subjects_is_an_error():
    body = _check({"adapter": "nats", "mode": "inbound"})
    assert body["ok"] is False and _row(body, "subjects")["level"] == "error"


# -- payShield: Test connection shows what NC said -------------------------------


async def test_payshield_test_returns_lmk_check_and_firmware():
    sim = PayShieldSimulator({"host": "127.0.0.1", "port": 0})
    port = await sim.start()
    try:
        result = await m.test_connection(m.TestConnectionRequest(config={
            "adapter": "payshield", "host": "127.0.0.1", "port": port, "header": "HDR1"}))
        assert result["ok"] is True, result
        health = result["health"]
        assert health["mode"] == "NC" and health["error_code"] == "00"
        assert health["firmware"] == "0007-E000" and len(health["lmk_check"]) == 16
        assert result["detail"] == (
            f"LMK check {health['lmk_check']} · firmware 0007-E000")
    finally:
        await sim.stop()


async def test_payshield_unreachable_keeps_the_reason():
    result = await m.test_connection(m.TestConnectionRequest(config={
        "adapter": "payshield", "host": "127.0.0.1", "port": _free_port(),
        "connect_timeout_sec": 1}))
    assert result["ok"] is False and result["error"]
    assert "detail" not in result


@pytest.mark.parametrize("code", ["68"])
async def test_payshield_error_code_is_reported(monkeypatch, code):
    """An HSM that answers NC with an error code: not healthy, code named."""
    from worker.adapters.hsm.adapter import HSMAdapter

    adapter = HSMAdapter({"host": "127.0.0.1", "port": 1})

    class _Conn:
        async def send(self, command, data):
            return {"error_code": code, "data": ""}

    monkeypatch.setattr(adapter, "_pick", lambda: _Conn())
    assert await adapter.health_check() is False
    assert adapter.last_health["error"] == f"HSM error {code}"
    assert "detail" not in adapter.last_health
