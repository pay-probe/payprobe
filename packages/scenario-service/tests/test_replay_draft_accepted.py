"""A replay draft (ADR-0018) is accepted by the real scenario model and comes
back unchanged: list-valued ``expected`` (``de_list``), ``${request.*}`` echo
references, generator tokens in the payload, and ``card_pool``.

The orchestrator tests mock the POST to scenario-service; this one closes that
seam by storing a draft the worker's builder produced."""

import os

os.environ["DATABASE_URL"] = ":memory:"

import pytest
from fastapi.testclient import TestClient
from worker.adapters.tcp.capture import CaptureBuffer, build_scenario_draft

from api.main import app

PAN = "5111111111111118"


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def test_a_replay_draft_stores_and_reads_back_unchanged(client):
    buf = CaptureBuffer()
    buf.add("c2u", {"mti": "0200", "de": {"2": PAN, "4": "000000001000", "11": "000001"}}, conn=1)
    buf.add(
        "u2c",
        {"mti": "0210", "de": {"2": PAN, "11": "000001", "38": "AUTH01", "39": "00", "44": "R"}},
        conn=1,
    )
    draft = build_scenario_draft(buf.rows(), "replayed", card_pool="test-cards")
    draft.pop("_report")

    res = client.post("/scenarios", json={"scenario": draft})
    assert res.status_code == 201, res.text
    stored = client.get(f"/scenarios/{res.json()['id']}").json()

    assert stored["card_pool"] == "test-cards"
    step = stored["steps"][0]
    assert step["payload"] == draft["steps"][0]["payload"]
    assert step["payload"]["values"]["2"] == "${card.pan}"
    got = {a["field"]: (a["operator"], a["expected"]) for a in step["assertions"]}
    assert got["de_list"] == ("eq", [2, 11, 38, 39, 44])
    assert got["fields.2"] == ("eq", "${request.values.2}")
    assert got["fields.44"] == ("eq", "R")
    assert PAN not in res.text
