"""ADR-0019 in the orchestrator: saved simulators and sign-offs written before
the key are encrypted at the next load, a sign-off stays verifiable, and the
service does not start outside dev without a key."""

import payprobe_common.crypto as pc
import pytest
from fastapi.testclient import TestClient
from payprobe_common.crypto import SecretBox

import orchestrator.api.simulator_store as sim_mod
from orchestrator.api.signoff_store import SignoffStore
from orchestrator.api.simulator_store import SimulatorStore

MAC_KEY = "00112233445566778899AABBCCDDEEFF"


@pytest.fixture()
def box():
    return SecretBox(key=SecretBox.generate_key())


def test_saved_simulator_secrets_are_encrypted_on_load(tmp_path, box, monkeypatch):
    path = tmp_path / "simulators.json"
    # written while no key was set
    monkeypatch.setattr(sim_mod, "default_box", SecretBox(key=None))
    SimulatorStore(str(path)).create({"label": "host", "config": {"mac": {"key": MAC_KEY}}})
    assert MAC_KEY in path.read_text()

    monkeypatch.setattr(sim_mod, "default_box", box)
    store = SimulatorStore(str(path))
    assert MAC_KEY not in path.read_text() and "enc:v1:" in path.read_text()
    assert store._items["host"]["config"]["mac"]["key"] == MAC_KEY


def test_signoff_is_encrypted_on_load_and_its_evidence_is_unchanged(tmp_path, box):
    path = tmp_path / "signoffs.json"
    snapshot = {
        "run_id": "r1", "verdict": "GO", "gate_result": {}, "provenance": {},
        "content_hash": "abc", "summary": {"env": {"api_key": "sk-live-123"}},
    }
    sid = SignoffStore(str(path)).create(snapshot)["id"]  # passthrough box: plaintext
    assert "sk-live-123" in path.read_text()

    store = SignoffStore(str(path), box=box)
    assert "sk-live-123" not in path.read_text()
    got = store.get(sid)
    assert got["summary"] == snapshot["summary"] and got["content_hash"] == "abc"


def test_orchestrator_does_not_start_in_prod_without_a_key(monkeypatch):
    import orchestrator.api.main as m

    monkeypatch.setenv("PAYPROBE_ENV", "prod")
    monkeypatch.setattr(pc, "default_box", SecretBox(key=None))
    with pytest.raises(RuntimeError, match="orchestrator: PAYPROBE_SECRET_KEY is required"), TestClient(m.app):
        pass
