"""The MCP tool ``delete_connection`` asks the registry which scenarios use a
connection before it deletes it (ADR-0022, defect 4, item 24).

The registry's route ``DELETE /connections/{name}`` stays unguarded on
purpose: the assistant's journal revert deletes through it. So the question
is asked here, in the tool, and every answer that is not "no scenario uses
it" sends no DELETE.
"""
import inspect
import urllib.parse

import pytest

from mcp_server import registry, tools


class Registry:
    """Stands in for ``tools._request``. It routes on the path the URL really
    carries, as a server would: a query string or a fragment in the URL is
    not part of the path."""

    def __init__(self, usage=None, error=None):
        self.usage = usage if usage is not None else {}
        self.error = error
        self.seen: list[tuple[str, str]] = []

    def __call__(self, method, url, body=None, raw=False):
        path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
        self.seen.append((method, urllib.parse.urlsplit(url).path))
        if method == "GET" and path.endswith("/usage"):
            if self.error:
                raise RuntimeError(self.error)
            name = path[len("/connections/"):-len("/usage")]
            if name not in self.usage:
                raise RuntimeError(f"HTTP 404 {url}: no connection '{name}'")
            answer = self.usage[name]
            return answer(name) if callable(answer) else answer
        if method == "DELETE":
            return None
        raise AssertionError(f"unexpected call {method} {url}")

    @property
    def deletes(self):
        return [path for method, path in self.seen if method == "DELETE"]


def _usage(name, *uses):
    return {"connection": name, "scenarios": list(uses), "total": len(uses)}


def _use(sid, name=None, how=("pick",)):
    return {"id": sid, "name": name or sid, "how": list(how)}


@pytest.fixture()
def reg(monkeypatch):
    def install(**kw):
        fake = Registry(**kw)
        monkeypatch.setattr(tools, "_request", fake)
        return fake
    return install


def test_an_unused_connection_is_deleted_after_the_usage_was_read(reg):
    fake = reg(usage={"sw": _usage("sw")})
    assert tools.delete_connection("sw") == {"deleted": "sw"}
    assert fake.seen == [("GET", "/connections/sw/usage"), ("DELETE", "/connections/sw")]


def test_a_connection_in_use_is_refused_and_no_delete_is_sent(reg):
    fake = reg(usage={"sw": _usage("sw", _use("s1", "Purchase"),
                                   _use("s2", "Refund", how=("default",)))})
    with pytest.raises(RuntimeError) as exc:
        tools.delete_connection("sw")
    text = str(exc.value)
    assert "connection 'sw' is still used by 2 scenario(s)" in text
    assert "'Purchase'" in text and "'Refund' (as the default of its type)" in text
    assert "nothing was deleted" in text
    assert fake.deletes == []


def test_a_long_list_names_five_and_counts_the_rest(reg):
    uses = [_use(f"s{i}") for i in range(8)]
    fake = reg(usage={"sw": _usage("sw", *uses)})
    with pytest.raises(RuntimeError) as exc:
        tools.delete_connection("sw")
    text = str(exc.value)
    assert "8 scenario(s)" in text and "and 3 more" in text
    assert "'s4'" in text and "'s5'" not in text
    assert fake.deletes == []


def test_a_scenario_without_a_name_is_named_by_its_id(reg):
    fake = reg(usage={"sw": _usage("sw", {"id": "abc", "name": "", "how": ["group"]})})
    with pytest.raises(RuntimeError, match="'abc'"):
        tools.delete_connection("sw")
    assert fake.deletes == []


def test_refused_when_the_registry_cannot_be_asked(reg):
    fake = reg(error="cannot reach http://registry: refused")
    with pytest.raises(RuntimeError) as exc:
        tools.delete_connection("sw")
    assert "cannot check which scenarios use connection 'sw'" in str(exc.value)
    assert "cannot reach http://registry: refused" in str(exc.value)
    assert "nothing was deleted" in str(exc.value)
    assert fake.deletes == []


@pytest.mark.parametrize("failure", [
    TimeoutError("timed out"),          # a read timeout is not a URLError
    ValueError("Expecting value"),      # a body that is not JSON
])
def test_refused_on_a_failure_the_http_helper_does_not_wrap(reg, monkeypatch, failure):
    fake = reg(usage={"sw": _usage("sw")})

    def broken(method, url, body=None, raw=False):
        if method == "GET":
            raise failure
        return fake(method, url, body, raw)

    monkeypatch.setattr(tools, "_request", broken)
    with pytest.raises(RuntimeError) as exc:
        tools.delete_connection("sw")
    assert "cannot check which scenarios use connection 'sw'" in str(exc.value)
    assert str(failure) in str(exc.value) and "nothing was deleted" in str(exc.value)
    assert fake.deletes == []


def test_refused_when_the_registry_has_no_usage_route_or_no_such_connection(reg):
    fake = reg(usage={})  # every usage read is a 404
    with pytest.raises(RuntimeError) as exc:
        tools.delete_connection("ghost")
    assert "HTTP 404" in str(exc.value) and "nothing was deleted" in str(exc.value)
    assert fake.deletes == []


@pytest.mark.parametrize("answer", [
    None,
    [],
    "ok",
    {},
    {"ok": True},
    {"connection": "sw"},
    {"connection": "sw", "scenarios": None, "total": 0},
    {"connection": "sw", "scenarios": {}, "total": 0},
    {"scenarios": [], "total": 0},
    {"connection": "other", "scenarios": [], "total": 0},
    {"connection": "sw", "scenarios": [], "total": 2},
    {"connection": "sw", "scenarios": [], "total": "0"},
    {"connection": "sw", "scenarios": []},
])
def test_an_answer_that_is_not_the_usage_of_this_connection_refuses(reg, answer):
    fake = reg(usage={"sw": answer})
    with pytest.raises(RuntimeError) as exc:
        tools.delete_connection("sw")
    assert "cannot check which scenarios use connection 'sw'" in str(exc.value)
    assert "nothing was deleted" in str(exc.value)
    assert fake.deletes == []


@pytest.mark.parametrize("name, segment", [
    ("sw?x", "sw%3Fx"),
    ("sw#x", "sw%23x"),
    ("a b", "a%20b"),
    ("a/b", "a%2Fb"),
    ("sw/usage", "sw%2Fusage"),
])
def test_the_name_is_one_path_segment_in_both_calls(reg, name, segment):
    """An unquoted ``sw?x`` would read the usage of ``sw`` and then delete
    ``sw``. Quoted, the registry is asked about the name the tool was given;
    here it knows only ``sw`` (unused), so the odd names are refused."""
    fake = reg(usage={"sw": _usage("sw")})
    with pytest.raises(RuntimeError, match="nothing was deleted"):
        tools.delete_connection(name)
    assert fake.seen == [("GET", f"/connections/{segment}/usage")]

    fake = reg(usage={name: _usage(name)})
    tools.delete_connection(name)
    assert fake.seen == [("GET", f"/connections/{segment}/usage"),
                         ("DELETE", f"/connections/{segment}")]


def test_the_tool_takes_the_name_and_nothing_that_skips_the_question():
    """No ``force``: a model would pass it. A person deletes a connection in
    use from the Connections page, which shows who uses it."""
    assert list(inspect.signature(tools.delete_connection).parameters) == ["name"]


def test_the_description_says_when_the_tool_refuses():
    doc = inspect.getdoc(tools.delete_connection)
    assert "/usage" in doc and "nothing is deleted" in doc.lower()
    spec = {name: hints for name, _title, hints in registry.TOOL_SPECS}
    assert spec["delete_connection"] == registry.DELETE
