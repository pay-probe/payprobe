"""ADR-0019: the secret key is required outside dev, every scenario-service
store encrypts plaintext written before the key at the next load, and secret
variables are encrypted at rest."""

import json

import payprobe_common.crypto as pc
import pytest
from fastapi.testclient import TestClient

from api.connection_store import ConnectionStore
from api.crypto import SecretBox, require_secret_key
from api.environment_store import EnvironmentStore
from api.nats_server_store import NatsServerStore
from api.test_data_store import TestDataStore
from api.variable_store import VariableStore

ENC = "enc:v1:"


@pytest.fixture()
def box():
    return SecretBox(key=SecretBox.generate_key())


# -- require_secret_key -------------------------------------------------------


@pytest.mark.parametrize("env", ["dev", "development", "test", "local", "DEV"])
def test_dev_environments_run_without_a_key(monkeypatch, env):
    monkeypatch.setenv("PAYPROBE_ENV", env)
    require_secret_key("svc", SecretBox(key=None))


@pytest.mark.parametrize("env", ["prod", "staging", ""])
def test_any_other_environment_refuses_without_a_key(monkeypatch, env):
    monkeypatch.setenv("PAYPROBE_ENV", env)
    with pytest.raises(RuntimeError) as err:
        require_secret_key("scenario-service", SecretBox(key=None))
    text = str(err.value)
    assert text.startswith("scenario-service: PAYPROBE_SECRET_KEY is required")
    assert "openssl rand -base64 32" in text


def test_a_key_satisfies_prod(monkeypatch, box):
    monkeypatch.setenv("PAYPROBE_ENV", "prod")
    require_secret_key("svc", box)


def test_scenario_service_does_not_start_in_prod_without_a_key(monkeypatch):
    from api.main import app

    monkeypatch.setenv("PAYPROBE_ENV", "prod")
    monkeypatch.setattr(pc, "default_box", SecretBox(key=None))
    with pytest.raises(RuntimeError, match="PAYPROBE_SECRET_KEY is required"), TestClient(app):
        pass


# -- re-encrypt on load -------------------------------------------------------


@pytest.mark.parametrize(
    "store_cls,top,doc",
    [
        (ConnectionStore, "connections",
         {"adapter": "http", "base_url": "https://h", "auth": {"password": "hunter2"}}),
        (NatsServerStore, "nats_servers",
         {"servers": ["nats://h:4222"], "password": "hunter2"}),
        (EnvironmentStore, "environments",
         {"adapters": {"x": {"password": "hunter2"}}}),
    ],
)
def test_plaintext_written_before_the_key_is_encrypted_on_load(tmp_path, box, store_cls, top, doc):
    path = tmp_path / "store.json"
    path.write_text(json.dumps({top: {"one": doc}}))  # written while no key was set

    store_cls(str(path), secret_box=box)

    on_disk = path.read_text()
    assert "hunter2" not in on_disk and ENC in on_disk
    # the next start finds nothing to do and reads the same plaintext back
    mtime = path.stat().st_mtime_ns
    again = store_cls(str(path), secret_box=box)
    assert path.stat().st_mtime_ns == mtime
    assert "hunter2" in json.dumps(getattr(again, {"connections": "_connections",
                                                   "nats_servers": "_servers",
                                                   "environments": "_envs"}[top]))


def test_no_key_leaves_the_file_alone(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"connections": {"one": {"adapter": "http", "password": "p"}}}))
    before = path.read_text()
    ConnectionStore(str(path), secret_box=SecretBox(key=None))
    assert path.read_text() == before


def test_test_data_key_material_is_encrypted_on_load(tmp_path, box):
    path = tmp_path / "td.json"
    path.write_text(json.dumps({"keys": {"zmk1": {"name": "zmk1", "value": "0123456789ABCDEF"}}}))
    store = TestDataStore(str(path), secret_box=box)
    assert "0123456789ABCDEF" not in path.read_text()
    assert store._data["keys"]["zmk1"]["value"] == "0123456789ABCDEF"


# -- secret variables ----------------------------------------------------------


def test_secret_variables_are_encrypted_at_rest(tmp_path, box):
    path = tmp_path / "vars.json"
    store = VariableStore(str(path), secret_box=box)
    store.set_global({"host": "h1", "api_pass": "s3cret", "pin_try": 3}, secrets=["api_pass", "pin_try"])
    store.set_project("p1", {"token": "t0k"}, secrets=["token"])

    disk = json.loads(path.read_text())
    assert disk["global"]["host"] == "h1"  # not secret: readable
    assert disk["global"]["api_pass"].startswith(ENC)
    assert disk["global"]["pin_try"].startswith(ENC)
    assert disk["project"]["p1"]["token"].startswith(ENC)
    # in memory, and after a restart, the values are usable
    assert store.get_global()["api_pass"] == "s3cret"
    again = VariableStore(str(path), secret_box=box)
    assert again.get_global()["api_pass"] == "s3cret"
    assert again.get_global()["pin_try"] == "3"  # a secret reads back as a string
    assert again.get_project("p1")["token"] == "t0k"


def test_plaintext_secret_variables_are_encrypted_on_load(tmp_path, box):
    path = tmp_path / "vars.json"
    path.write_text(json.dumps({
        "global": {"api_pass": "s3cret", "host": "h1"}, "project": {}, "set": {},
        "secret_names": {"global": ["api_pass"], "project": {}, "set": {}},
    }))
    store = VariableStore(str(path), secret_box=box)
    assert "s3cret" not in path.read_text()
    assert store.get_global()["api_pass"] == "s3cret"
