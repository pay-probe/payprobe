"""The "recent requests" list of a simulator or a participant is redacted
(ADR-0021 phase 0 item 2). `received` keeps the decoded requests as they came,
because the responder still answers from them; the API never returns them
clear.
"""
import json
import os

os.environ["DISABLE_SCHEDULER"] = "1"

from orchestrator.api import main as m  # noqa: E402
from worker.adapters.tcp.adapter import TcpAdapter  # noqa: E402

PAN = "4111111111111111"
PAN_MASKED = "411111******1111"

FLOW = {
    "id": "issuer",
    "name": "Issuer",
    "protocol": "iso8583",
    "nodes": [
        {"id": "t", "kind": "trigger"},
        {"id": "r", "kind": "reply", "payload": {"echo": ["11"], "set": {"39": "00"}}},
    ],
    "edges": [{"source": "t", "source_port": "out", "target": "r"}],
}


async def _send(port: int) -> None:
    adapter = TcpAdapter({"host": "127.0.0.1", "port": port,
                          "sign_on": {"enabled": False},
                          "reconnect": {"enabled": False}, "response_timeout_sec": 2})
    await adapter.connect()
    try:
        res = await adapter.execute("send_0200", {"amount": 1000, "pan": PAN})
        assert res.response_payload["response_code"] == "00"
    finally:
        await adapter.disconnect()


async def test_simulator_log_is_redacted():
    m.SIMULATORS.clear()
    started = await m.start_simulator(m.SimulatorDraft(
        label="issuer-sim",
        config={"protocol": "iso8583", "default": {"echo": ["11"], "set": {"39": "00"}}},
    ))
    sid = started["id"]
    try:
        await _send(started["port"])
        # the responder itself still holds the request as it came
        assert m.SIMULATORS[sid].received[-1]["de"]["2"] == PAN

        for detail in (await m.get_simulator(sid), await m.simulator_metrics(sid)):
            assert detail["log"][-1]["mti"] == "0200"
            assert detail["log"][-1]["de"]["2"] == PAN_MASKED
            assert PAN not in json.dumps(detail["log"], default=str)
    finally:
        await m.stop_simulator(sid)


async def test_participant_log_and_traces_are_redacted(monkeypatch):
    async def _fake_get(url):
        if url.endswith("/participant-flows/issuer"):
            return FLOW
        raise AssertionError(f"unexpected fetch: {url}")

    m.PARTICIPANTS.clear()
    monkeypatch.setattr(m, "_http_get_json", _fake_get)
    monkeypatch.setattr(m, "_CAPTURE_ENABLED", True)
    started = await m.start_participant(m.StartParticipant(flow_id="issuer"))
    pid = started["id"]
    try:
        await _send(started["port"])
        detail = await m.get_participant(pid)
        assert detail["log"][-1]["de"]["2"] == PAN_MASKED
        assert detail["traces"], "capture is on, so the hop is recorded"
        assert detail["traces"][-1]["request"]["de"]["2"] == PAN_MASKED
        assert PAN not in json.dumps([detail["log"], detail["traces"]], default=str)
    finally:
        await m.stop_participant(pid)
