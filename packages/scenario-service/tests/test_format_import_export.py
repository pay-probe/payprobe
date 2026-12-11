"""Message Format export / import: one JSON file moves custom formats between
installations with their ids, an import is all or nothing, an id that already
exists is refused unless the caller picks replace or skip, a built-in id is
never written, and a clear MAC key never leaves in a file."""

import json
import os

os.environ["DATABASE_URL"] = ":memory:"

import pytest
from fastapi.testclient import TestClient

from api.format_store import FormatImportError, FormatStore, export_document
from api.main import app

KIND = "payprobe.message-formats"
INLINE_KEY = "0123456789ABCDEFFEDCBA9876543210"  # synthetic test key


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _custom(client, name="POS host dialect", version="1987", **definition_changes) -> dict:
    """A custom ISO 8583 format: the 1987 table plus the given definition keys."""
    f = client.post("/formats/iso8583-1987/clone", json={"name": name, "version": version}).json()
    if definition_changes:
        draft = {k: f[k] for k in ("protocol", "name", "version", "group", "description")}
        draft["definition"] = {**f["definition"], **definition_changes}
        r = client.put(f"/formats/{f['id']}", json=draft)
        assert r.status_code == 200, r.text
        f = r.json()
    return f


def _entry(name="Acme dialect", **over) -> dict:
    return {
        "protocol": "iso8583",
        "name": name,
        "version": "1",
        "definition": {"encoding": "ascii", "fields": {
            "2": {"name": "PAN", "len_type": "llvar", "length": 19, "type": "n"}}},
        **over,
    }


def _file(*entries) -> str:
    return json.dumps({"kind": KIND, "version": 1, "formats": list(entries)})


def _import(client, body, **params):
    return client.post("/formats/import", content=body, params=params)


# -- export -------------------------------------------------------------------

def test_export_one_format_is_a_marked_json_file_with_its_id(client):
    f = _custom(client)
    res = client.get(f"/formats/{f['id']}/export")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("application/json")
    assert 'filename="POS_host_dialect-1987.json"' in res.headers["content-disposition"]
    doc = res.json()
    assert doc["kind"] == KIND and doc["version"] == 1 and doc["keys_omitted"] == []
    (entry,) = doc["formats"]
    assert entry["id"] == f["id"] and entry["definition"] == f["definition"]
    assert "builtin" not in entry and "updated_at" not in entry  # no server fields


def test_export_file_name_falls_back_to_the_id(client):
    r = client.post("/formats", json=_entry("ფორმატი", version=""))
    fid = r.json()["id"]
    res = client.get(f"/formats/{fid}/export")
    assert f'filename="{fid}.json"' in res.headers["content-disposition"]
    assert res.json()["formats"][0]["name"] == "ფორმატი"  # UTF-8 kept in the body


def test_export_all_holds_custom_formats_only(client):
    assert client.get("/formats/export").json()["formats"] == []  # a fresh registry
    a, b = _custom(client, "a"), _custom(client, "b")
    res = client.get("/formats/export")
    assert 'filename="message-formats.json"' in res.headers["content-disposition"]
    assert [e["id"] for e in res.json()["formats"]] == [a["id"], b["id"]]


def test_export_refuses_a_builtin_and_an_unknown_id(client):
    r = client.get("/formats/iso8583-1987/export")
    assert r.status_code == 400 and "clone" in r.json()["detail"]
    assert client.get("/formats/nope/export").status_code == 404


# -- round trip ---------------------------------------------------------------

def test_round_trip_restores_the_same_id_and_definition(client):
    mac = {"field": 64, "algorithm": "retail_mac", "key": "${key.SWITCH_MAK}", "length": 8}
    f = _custom(client, bitmap_encoding="binary", mac=mac)
    fields = f["definition"]["fields"]
    fields["48"] = {**fields["48"], "encoding": "ebcdic"}  # a per-field override
    draft = {k: f[k] for k in ("protocol", "name", "version", "group", "description", "definition")}
    f = client.put(f"/formats/{f['id']}", json=draft).json()

    exported = client.get(f"/formats/{f['id']}/export")
    assert exported.json()["keys_omitted"] == []  # a key reference holds no material
    assert client.delete(f"/formats/{f['id']}").status_code == 204

    res = _import(client, exported.text)
    assert res.status_code == 200, res.text
    assert res.json() == {"created": [f["id"]], "replaced": [], "skipped": [], "keys_missing": []}
    back = client.get(f"/formats/{f['id']}").json()
    assert back["definition"] == f["definition"]  # fields, presence, mti, bitmap, mac
    assert back["definition"]["mac"]["key"] == "${key.SWITCH_MAK}"
    assert back["builtin"] is False
    assert {k: back[k] for k in ("name", "version", "group", "description")} == {
        k: f[k] for k in ("name", "version", "group", "description")}


def test_import_reads_a_version_1_file_written_by_hand(client):
    """The stored shape of version 1: later readers must keep reading it."""
    body = ('{"kind": "payprobe.message-formats", "version": 1, "formats": [{"id": "acme-1", '
            '"protocol": "iso20022", "name": "Acme pacs.008", "version": "1", "group": "Acme", '
            '"description": "", "definition": {"message_type": "pacs.008.001.08", '
            '"namespace": "urn:iso:std:iso:20022:tech:xsd:pacs.008.001.08", "root": "Document"}}], '
            '"keys_omitted": []}')
    assert _import(client, body).json()["created"] == ["acme-1"]
    assert client.get("/formats/acme-1").json()["group"] == "Acme"


def test_import_accepts_one_bare_format_and_gives_it_an_id(client):
    res = _import(client, json.dumps(_entry("Acme dialect")))
    assert res.status_code == 200, res.text
    assert res.json()["created"] == ["acme-dialect-1"]
    # the same file again: no id in it, so no conflict, the next free id
    assert _import(client, json.dumps(_entry("Acme dialect"))).json()["created"] == ["acme-dialect-1-2"]


# -- conflicts ----------------------------------------------------------------

def test_existing_id_is_a_409_and_nothing_is_written(client):
    f = _custom(client)
    body = _file(_entry("brand new", id="brand-new"), _entry("changed", id=f["id"]))
    res = _import(client, body)
    assert res.status_code == 409
    detail = res.json()["detail"]
    assert detail["total"] == 2
    assert detail["conflicts"] == [{"id": f["id"], "name": "changed", "builtin": False}]
    assert client.get("/formats/brand-new").status_code == 404  # all or nothing
    assert client.get(f"/formats/{f['id']}").json()["name"] == f["name"]


def test_replace_overwrites_and_skip_keeps_the_stored_format(client):
    f = _custom(client)
    body = _file(_entry("brand new", id="brand-new"), _entry("changed", id=f["id"]))

    skipped = _import(client, body, on_conflict="skip").json()
    assert skipped["created"] == ["brand-new"] and skipped["skipped"] == [f["id"]]
    assert client.get(f"/formats/{f['id']}").json()["name"] == f["name"]

    replaced = _import(client, body, on_conflict="replace").json()
    assert replaced["replaced"] == ["brand-new", f["id"]] and replaced["created"] == []
    assert client.get(f"/formats/{f['id']}").json()["name"] == "changed"
    assert len([x for x in client.get("/formats").json() if x["id"] == f["id"]]) == 1


def test_a_builtin_id_is_never_written(client):
    body = _file(_entry("shadow", id="iso8583-1987"), _entry("ok", id="ok-1"))
    res = _import(client, body)
    assert res.status_code == 409
    assert res.json()["detail"]["conflicts"] == [
        {"id": "iso8583-1987", "name": "shadow", "builtin": True}]

    res = _import(client, body, on_conflict="replace")
    assert res.status_code == 200
    assert res.json()["skipped"] == ["iso8583-1987"] and res.json()["created"] == ["ok-1"]
    builtin = client.get("/formats/iso8583-1987").json()
    assert builtin["builtin"] is True and builtin["name"] == "ISO8583 1987 (ASCII)"


# -- refusals -----------------------------------------------------------------

def test_one_bad_entry_refuses_the_whole_file(client):
    bad = _entry("typo", id="typo-1")
    bad["definition"]["bitmap_encoding"] = "raw"
    res = _import(client, _file(_entry("good", id="good-1"), bad))
    assert res.status_code == 422
    assert "formats[1] (typo)" in res.json()["detail"]
    assert "bitmap_encoding cannot be 'raw'" in res.json()["detail"]
    assert client.get("/formats/good-1").status_code == 404


@pytest.mark.parametrize("body, reason", [
    ("", "empty"),
    ("{not json", "not valid JSON"),
    ("[]", "must be a JSON object"),
    ('{"name": "x"}', "not a message format export"),
    ('{"kind": "payprobe.scenario", "formats": []}', "kind is 'payprobe.scenario'"),
    ('{"kind": "payprobe.message-formats", "version": 2, "formats": []}', "newer than this server"),
    ('{"kind": "payprobe.message-formats", "version": 1, "formats": []}', "holds no formats"),
    ('{"formats": ["x"]}', "formats[0]: must be an object"),
    ('{"formats": [{"name": "no protocol"}]}', "formats[0] (no protocol)"),
])
def test_unreadable_files_are_422(client, body, reason):
    res = _import(client, body)
    assert res.status_code == 422, res.text
    assert reason in res.json()["detail"]


@pytest.mark.parametrize("fid", ["export", "import", "a/b", "", "../x", 7])
def test_a_bad_id_is_refused(client, fid):
    res = _import(client, _file(_entry(id=fid)))
    assert res.status_code == 422 and "id must be" in res.json()["detail"]


def test_the_same_id_twice_in_a_file_is_refused(client):
    res = _import(client, _file(_entry("a", id="dup"), _entry("b", id="dup")))
    assert res.status_code == 422 and "appears twice" in res.json()["detail"]
    assert client.get("/formats/dup").status_code == 404


def test_unknown_on_conflict_is_422(client):
    assert _import(client, _file(_entry()), on_conflict="merge").status_code == 422


def test_reserved_ids_are_not_generated(client):
    r = client.post("/formats", json=_entry("export", version=""))
    assert r.status_code == 201 and r.json()["id"] == "export-2"
    assert client.get("/formats/export").json()["kind"] == KIND  # the route still answers


# -- key material -------------------------------------------------------------

def test_a_clear_mac_key_never_leaves_in_a_file(client):
    mac = {"field": 64, "algorithm": "retail_mac", "key": INLINE_KEY, "length": 8}
    f = _custom(client, mac=mac)

    for res in (client.get(f"/formats/{f['id']}/export"), client.get("/formats/export")):
        assert INLINE_KEY not in res.text
        doc = res.json()
        assert doc["keys_omitted"] == [f["id"]]
        assert doc["formats"][0]["definition"]["mac"] == {
            "field": 64, "algorithm": "retail_mac", "length": 8}
    # the stored format is untouched by the export
    assert client.get(f"/formats/{f['id']}").json()["definition"]["mac"]["key"] == INLINE_KEY

    exported = client.get(f"/formats/{f['id']}/export").text
    assert client.delete(f"/formats/{f['id']}").status_code == 204
    res = _import(client, exported).json()
    assert res["created"] == [f["id"]] and res["keys_missing"] == [f["id"]]
    assert "key" not in client.get(f"/formats/{f['id']}").json()["definition"]["mac"]


def test_any_secret_named_value_is_left_out_but_references_stay(client):
    f = _custom(client, mac={"field": 64, "algorithm": "aes_cmac", "key": "${key.MAK}"},
                vendor={"mac_key": INLINE_KEY, "zpk": "${key.ZPK}", "note": "kept"})
    doc = client.get(f"/formats/{f['id']}/export").json()
    assert doc["keys_omitted"] == [f["id"]]
    definition = doc["formats"][0]["definition"]
    assert definition["vendor"] == {"zpk": "${key.ZPK}", "note": "kept"}
    assert definition["mac"]["key"] == "${key.MAK}"
    assert definition["fields"] == f["definition"]["fields"]  # the DE table is untouched

    # the importing side is told which formats came without their key material
    assert client.delete(f"/formats/{f['id']}").status_code == 204
    assert _import(client, json.dumps(doc)).json()["keys_missing"] == [f["id"]]


# -- the file-backed store ----------------------------------------------------

def test_an_import_is_one_write_and_survives_a_restart(tmp_path):
    path = tmp_path / "formats.json"
    store = FormatStore(str(path))
    result = store.import_document(json.loads(_file(_entry("a", id="a-1"), _entry("b", id="b-1"))))
    assert result["created"] == ["a-1", "b-1"]
    assert set(json.loads(path.read_text())["formats"]) == {"a-1", "b-1"}

    reopened = FormatStore(str(path))
    assert [f.id for f in reopened.custom()] == ["a-1", "b-1"]
    # and the reopened registry exports what was imported
    assert [e["name"] for e in export_document(reopened.custom())["formats"]] == ["a", "b"]


def test_a_refused_import_leaves_the_file_untouched(tmp_path):
    path = tmp_path / "formats.json"
    store = FormatStore(str(path))
    store.import_document(json.loads(_file(_entry("a", id="a-1"))))
    before = path.read_text()
    with pytest.raises(FormatImportError):
        store.import_document(json.loads(_file(_entry("b", id="b-1"), {"name": "no protocol"})))
    assert path.read_text() == before
