"""HttpAdapter: a generic REST connection resolves named actions against a base
URL and maps the response into a StepResult. Network is stubbed."""

from worker.adapters.http.adapter import HttpAdapter
from worker.engine import http_runner
from worker.engine.http_runner import HttpResult


def _capture(monkeypatch):
    seen = {}

    async def fake_run_http(cfg, context, scope=None):
        seen["cfg"] = cfg
        seen["context"] = context
        return HttpResult(
            ok=True,
            status_code=200,
            response={"status_code": 200, "body": {"ok": True}},
            request={"method": cfg["method"], "url": cfg["url"]},
        )

    monkeypatch.setattr(http_runner, "run_http", fake_run_http)
    return seen


async def test_action_resolves_method_path_and_body(monkeypatch):
    seen = _capture(monkeypatch)
    a = HttpAdapter(
        {
            "base_url": "https://api.example.com/v1/",
            "headers": {"X-Tenant": "acme"},
            "actions": {"authorize": {"method": "POST", "path": "/payments"}},
        }
    )
    await a.connect()
    res = await a.execute("authorize", {"amount": 100})
    assert res.success
    assert seen["cfg"]["method"] == "POST"
    assert seen["cfg"]["url"] == "https://api.example.com/v1/payments"  # base + path
    assert seen["cfg"]["sendBody"] is True and seen["cfg"]["body"] == {"amount": 100}
    assert {"name": "X-Tenant", "value": "acme"} in seen["cfg"]["headers"]
    assert res.response_payload["body"] == {"ok": True}


async def test_unknown_action_defaults_to_get(monkeypatch):
    seen = _capture(monkeypatch)
    a = HttpAdapter({"base_url": "https://api.example.com"})
    await a.connect()
    await a.execute("/health", {})
    assert seen["cfg"]["method"] == "GET"
    assert seen["cfg"]["url"] == "https://api.example.com/health"
    assert seen["cfg"]["sendBody"] is False


async def test_registry_maps_http_to_http_adapter():
    from worker.adapters.registry import ADAPTER_MAP

    assert ADAPTER_MAP.get("http") is HttpAdapter


async def test_missing_base_url_fails_fast_at_connect():
    """No base_url must be a clear connect-time config error, not httpx's
    'UnsupportedProtocol' at send time."""
    import pytest

    a = HttpAdapter({"actions": {"authorize": {"method": "POST"}}})
    with pytest.raises(ValueError, match="no usable base_url"):
        await a.connect()


async def test_schemeless_base_url_fails_fast_at_connect():
    import pytest

    a = HttpAdapter({"base_url": "api.example.com/v1"})
    with pytest.raises(ValueError, match="http:// or https://"):
        await a.connect()


# -- ``query`` and ``body_omit`` (ADR-0022, Decision 37) -----------------------


async def test_an_action_without_the_new_keys_is_sent_as_before(monkeypatch):
    seen = _capture(monkeypatch)
    a = HttpAdapter(
        {
            "base_url": "https://api.example.com",
            "actions": {"update": {"method": "PUT", "path": "/orders/${request.id}"}},
        }
    )
    await a.connect()
    await a.execute("update", {"id": "o1", "note": "x"})
    cfg = seen["cfg"]
    assert cfg["sendQueryParameters"] is False and cfg["queryParameters"] == []
    assert cfg["sendBody"] is True and cfg["body"] == {"id": "o1", "note": "x"}


async def test_query_sends_only_the_payload_keys_that_are_present(monkeypatch):
    seen = _capture(monkeypatch)
    a = HttpAdapter(
        {
            "base_url": "https://api.example.com",
            "actions": {
                "list": {"method": "GET", "path": "/orders", "query": ["status", "limit", "open"]}
            },
        }
    )
    await a.connect()
    await a.execute("list", {"status": "paid", "limit": None, "open": True})
    cfg = seen["cfg"]
    assert cfg["sendQueryParameters"] is True
    assert cfg["queryParameters"] == [
        {"name": "status", "value": "paid"},
        {"name": "open", "value": "true"},
    ]
    assert cfg["sendBody"] is False


async def test_body_omit_keeps_path_and_query_keys_out_of_the_body(monkeypatch):
    seen = _capture(monkeypatch)
    a = HttpAdapter(
        {
            "base_url": "https://api.example.com",
            "actions": {
                "update": {
                    "method": "PUT",
                    "path": "/orders/${request.id}",
                    "query": ["dry_run"],
                    "body_omit": ["id", "dry_run"],
                }
            },
        }
    )
    await a.connect()
    await a.execute("update", {"id": "o1", "dry_run": False, "note": "x"})
    cfg = seen["cfg"]
    assert cfg["body"] == {"note": "x"} and cfg["sendBody"] is True
    assert cfg["queryParameters"] == [{"name": "dry_run", "value": "false"}]
    # the path still reads the omitted key
    assert seen["context"]["request"]["id"] == "o1"


async def test_a_write_whose_every_key_is_a_parameter_sends_no_body(monkeypatch):
    seen = _capture(monkeypatch)
    a = HttpAdapter(
        {
            "base_url": "https://api.example.com",
            "actions": {
                "remove": {
                    "method": "DELETE",
                    "path": "/orders/${request.id}",
                    "body_omit": ["id"],
                }
            },
        }
    )
    await a.connect()
    await a.execute("remove", {"id": "o1"})
    assert seen["cfg"]["sendBody"] is False


async def test_the_two_keys_on_the_wire():
    """A real exchange over a loopback socket: the request line carries the
    path parameter and the query, the body carries neither."""
    import asyncio
    import json

    got: dict = {}

    async def serve(reader, writer):
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        got["line"] = head.split("\r\n", 1)[0]
        length = 0
        for line in head.split("\r\n"):
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1])
        got["body"] = json.loads(await reader.readexactly(length)) if length else None
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Content-Length: 11\r\nConnection: close\r\n\r\n" + b'{"ok":true}'
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    a = HttpAdapter(
        {
            "base_url": f"http://127.0.0.1:{port}/v1",
            "actions": {
                "get_order": {
                    "method": "GET",
                    "path": "/orders/${request.order-id}",
                    "query": ["expand"],
                },
                "update_order": {
                    "method": "PUT",
                    "path": "/orders/${request.order-id}",
                    "query": ["dry_run"],
                    "body_omit": ["order-id", "dry_run"],
                },
            },
        }
    )
    await a.connect()
    try:
        res = await a.execute("get_order", {"order-id": "o-7", "expand": "lines"})
        assert res.success, res.error
        assert got["line"] == "GET /v1/orders/o-7?expand=lines HTTP/1.1"
        assert got["body"] is None

        res = await a.execute("update_order", {"order-id": "o-7", "dry_run": True, "note": "x"})
        assert res.success, res.error
        assert got["line"] == "PUT /v1/orders/o-7?dry_run=true HTTP/1.1"
        assert got["body"] == {"note": "x"}
    finally:
        await a.disconnect()
        server.close()
        await server.wait_closed()
