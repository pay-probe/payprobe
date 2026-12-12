"""Proxy capture -> replay scenario through the orchestrator (ADR-0018).

``POST /simulators/{sid}/capture/save-as-scenario`` with the replay options:
the stored scenario carries the card pool, the tokenized request, the baseline
assertions and no card data; the response reports what the build did."""

import json

import pytest
from fastapi.testclient import TestClient
from worker.adapters.tcp.proxy import TcpProxy

import orchestrator.api.main as m

PAN = "5111111111111118"


@pytest.fixture()
def proxy():
    """A proxy that is registered but never started: the capture is filled by
    hand, the way the relay pumps fill it."""
    p = TcpProxy(
        {
            "kind": "proxy",
            "protocol": "iso8583",
            "host": "127.0.0.1",
            "port": 0,
            "upstream": {"host": "127.0.0.1", "port": 1},
            "capture": {"redact": False},  # the builder must mask anyway
        }
    )
    p.capture.add("c2u", {"mti": "0200", "de": {"2": PAN, "4": "000000001000", "11": "000007"}}, conn=1)
    p.capture.add("c2u", {"mti": "0200", "de": {"2": PAN, "4": "000000009999", "11": "000008"}}, conn=1)
    p.capture.add(
        "u2c",
        {"mti": "0210", "de": {"2": PAN, "11": "000007", "38": "AUTH01", "39": "00", "44": "R"}},
        conn=1,
    )
    m.SIMULATORS["px-replay"] = p
    yield p
    m.SIMULATORS.pop("px-replay", None)


@pytest.fixture()
def posted(monkeypatch):
    seen: dict = {}

    async def fake_post(url, body):
        seen["url"], seen["body"] = url, body
        return {"id": "sc-replay"}

    monkeypatch.setattr(m, "_http_post_json", fake_post)
    return seen


def test_save_capture_reports_and_stores_a_runnable_baseline(proxy, posted):
    with TestClient(m.app) as c:
        resp = c.post(
            "/simulators/px-replay/capture/save-as-scenario",
            json={"name": "replayed", "card_pool": "test-cards"},
        )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["scenario_id"] == "sc-replay" and body["steps"] == 1
    # the second request never got an answer: counted, not replayed
    assert body["unanswered"] == 1
    assert body["tokenized"] == ["2", "11"] and body["dropped"] == []
    assert body["warnings"] == []

    draft = posted["body"]["scenario"]
    assert posted["url"].endswith("/scenarios")
    assert "_report" not in draft and PAN not in json.dumps(draft)
    assert draft["card_pool"] == "test-cards"
    step = draft["steps"][0]
    assert step["payload"]["values"] == {
        "2": "${card.pan}",
        "4": "000000001000",
        "11": "${seq.stan(6)}",
    }
    expected = {a["field"]: a["expected"] for a in step["assertions"]}
    assert expected == {
        "mti": "0210",
        "de_list": [2, 11, 38, 39, 44],
        "fields.2": "${request.values.2}",
        "fields.11": "${request.values.11}",
        "fields.39": "00",
        "fields.44": "R",
    }


def test_save_capture_with_baseline_off_keeps_the_response_code_only(proxy, posted):
    with TestClient(m.app) as c:
        resp = c.post(
            "/simulators/px-replay/capture/save-as-scenario",
            json={"name": "replayed", "baseline": False, "tokenize": False},
        )
    assert resp.status_code == 201, resp.text
    assert resp.json()["warnings"] == [] and resp.json()["tokenized"] == []
    step = posted["body"]["scenario"]["steps"][0]
    assert step["assertions"] == [{"field": "response_code", "operator": "eq", "expected": "00"}]
    assert step["payload"]["values"]["2"] == "511111******1118"
