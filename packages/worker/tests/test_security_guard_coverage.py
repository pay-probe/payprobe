"""Every place the worker opens a connection calls the scope guard
(ADR-0021 phase 1 item 6).

This test reads the sources. It finds every call that opens a socket, starts
a subprocess or builds a client that will dial, and fails when the function
around it calls no guard. A new adapter that dials without one fails here.

A site is allowed without a guard only when it is on ``EXEMPT`` with its
reason. An entry that matches nothing fails too, so the list cannot rot.

Limit: the walk knows the calls listed below. A library it has never seen is
not found. A security run is still fenced from it: the adapter registry
builds only the TCP and the HTTP adapter inside a scope
(``test_security_run_worker.py``).
"""

import ast
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2]
ROOTS = ("worker", "payprobe_common")

#: a call is a dial when its dotted name ends with one of these.
DIAL_SUFFIXES = (
    "asyncio.open_connection",
    "asyncio.open_unix_connection",
    "socket.create_connection",
    "socket.socket",
    "grpc.aio.secure_channel",
    "grpc.aio.insecure_channel",
    "grpc.secure_channel",
    "grpc.insecure_channel",
    "nats.connect",
    "asyncpg.connect",
    "asyncpg.create_pool",
    "sqlite3.connect",
    "httpx.AsyncClient",
    "httpx.Client",
    "httpx.get",
    "httpx.post",
    "httpx.request",
    "aiohttp.ClientSession",
    "requests.get",
    "requests.post",
    "requests.request",
    "requests.Session",
    "urllib.request.urlopen",
    "aioredis.from_url",
    "redis.from_url",
    "Redis.from_url",
    "websockets.connect",
    "asyncio.create_subprocess_exec",
    "asyncio.create_subprocess_shell",
    "subprocess.run",
    "subprocess.Popen",
    "subprocess.check_output",
    "subprocess.check_call",
    "subprocess.call",
    "os.system",
    "os.popen",
)
#: and when it is one of these names, however it was imported.
DIAL_NAMES = {
    "open_connection",
    "create_connection",
    "urlopen",
    "AIOKafkaProducer",
    "AIOKafkaConsumer",
    "AIOKafkaAdminClient",
    "streamablehttp_client",
    "streamable_http_client",
    "stdio_client",
    "sse_client",
    "websocket_client",
    "create_subprocess_exec",
    "create_subprocess_shell",
    "create_pool",
}
#: calls that bind a listener. They accept, they do not dial.
LISTEN_SUFFIXES = ("asyncio.start_server", "web.TCPSite", "asyncio.start_unix_server")

GUARDS = {"guard_connect", "guard_unscoped", "_guard_request"}

#: ``(file, function)``: why this site needs no guard.
EXEMPT = {
    ("worker/load_worker.py", "_make_bus"): "the Redis control plane of the fleet, not a target",
    ("worker/flow_host.py", "_make_bus"): "the Redis control plane of the fleet, not a target",
    ("worker/adapters/db_probe/engines/sqlite.py", "connect"): "a local file, no socket",
    ("worker/engine/code_runner.py", "_probe_network_sandbox"): (
        "a local probe for network namespaces; it runs `true` and nothing else"
    ),
    ("worker/engine/code_validate.py", "_validate_node"): (
        "the editor's syntax check of a snippet by Node; the snippet is parsed, not run"
    ),
}
#: ``(file, function)`` of the listeners.
LISTENERS = {
    ("worker/adapters/tcp/responder.py", "start"),
    ("worker/adapters/http/responder.py", "start"),
}


def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _is(name: str, suffixes) -> bool:
    return any(name == s or name.endswith("." + s) for s in suffixes)


def _sites(packages: Path = PACKAGES):
    """Yield ``(file, function, line, call name, kind, guarded)``."""
    for root in ROOTS:
        for path in sorted((packages / root).rglob("*.py")):
            rel = path.relative_to(packages).as_posix()
            if "/tests/" in rel or rel.endswith("conftest.py"):
                continue
            tree = ast.parse(path.read_text(), filename=rel)
            functions = [
                n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]

            def enclosing(call: ast.Call, functions=functions):
                # the outermost function around the call: a guard anywhere in
                # it (a nested class or closure included) covers the site
                best = None
                for fn in functions:
                    inside = fn.lineno <= call.lineno <= (fn.end_lineno or fn.lineno)
                    if inside and (
                        best is None
                        or (fn.end_lineno - fn.lineno) > (best.end_lineno - best.lineno)
                    ):
                        best = fn
                return best

            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = _dotted(node.func)
                if not name:
                    continue
                last = name.rsplit(".", 1)[-1]
                if _is(name, LISTEN_SUFFIXES):
                    kind = "listen"
                elif _is(name, DIAL_SUFFIXES) or last in DIAL_NAMES:
                    kind = "dial"
                else:
                    continue
                fn = enclosing(node)
                fn_name = fn.name if fn is not None else "<module>"
                guarded = fn is not None and any(
                    isinstance(c, ast.Call) and _dotted(c.func).rsplit(".", 1)[-1] in GUARDS
                    for c in ast.walk(fn)
                )
                yield rel, fn_name, node.lineno, name, kind, guarded


def test_every_dial_site_calls_the_guard_or_is_exempt_with_a_reason():
    unguarded = [
        f"{rel}:{line} {name} in {fn}()"
        for rel, fn, line, name, kind, guarded in _sites()
        if kind == "dial" and not guarded and (rel, fn) not in EXEMPT
    ]
    assert not unguarded, (
        "these calls open a connection without the scope guard (ADR-0021). Call "
        "guard_connect (a tcp or http target) or guard_unscoped (anything a "
        "security run may not use) in the same function:\n  " + "\n  ".join(unguarded)
    )


def test_every_listener_is_a_known_listener():
    unknown = [
        f"{rel}:{line} {name} in {fn}()"
        for rel, fn, line, name, kind, _g in _sites()
        if kind == "listen" and (rel, fn) not in LISTENERS
    ]
    assert not unknown, "a new listener: add it to LISTENERS with care:\n  " + "\n  ".join(unknown)


def test_no_exemption_is_stale():
    seen = {(rel, fn) for rel, fn, _l, _n, kind, _g in _sites() if kind == "dial"}
    stale = sorted(set(EXEMPT) - seen)
    assert not stale, f"exempt sites that no longer dial, remove them: {stale}"
    listeners = {(rel, fn) for rel, fn, _l, _n, kind, _g in _sites() if kind == "listen"}
    assert LISTENERS <= listeners, sorted(LISTENERS - listeners)


def test_the_walk_finds_the_sites_it_should():
    """The sixteen target-facing sites mapped on 2026-12-26, by file."""
    guarded = {rel for rel, _fn, _l, _n, kind, g in _sites() if kind == "dial" and g}
    expected = {
        "worker/adapters/tcp/adapter.py",
        "worker/adapters/tcp/proxy.py",
        "worker/adapters/hsm/adapter.py",
        "worker/adapters/grpc/adapter.py",
        "worker/adapters/nats/adapter.py",
        "worker/adapters/kafka/adapter.py",
        "worker/adapters/messaging/avro.py",
        "worker/adapters/db_probe/engines/postgresql.py",
        "worker/engine/http_runner.py",
        "worker/adapters/http/webhooks.py",
        "worker/adapters/insight/adapter.py",
        "worker/adapters/mcp_client/adapter.py",
        "worker/engine/code_runner.py",
    }
    assert expected <= guarded, sorted(expected - guarded)


def test_the_walk_fails_on_an_unguarded_dial(tmp_path):
    """The test of the test: a new adapter that dials with no guard is found."""
    pkg = tmp_path / "worker" / "adapters" / "newthing"
    pkg.mkdir(parents=True)
    (pkg / "adapter.py").write_text(
        "import asyncio\n\n\n"
        "class NewAdapter:\n"
        "    async def connect(self):\n"
        "        return await asyncio.open_connection(self.host, self.port)\n"
    )
    (tmp_path / "payprobe_common").mkdir()
    found = [
        (rel, fn, guarded) for rel, fn, _l, _n, kind, guarded in _sites(tmp_path) if kind == "dial"
    ]
    assert found == [("worker/adapters/newthing/adapter.py", "connect", False)]
