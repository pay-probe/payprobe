"""No model starts security traffic or decides a gate (ADR-0021 Decision 10).

The security module has no tool: not in the MCP registry, not in the agent
toolkit. Nothing a model can call starts or stops a security run, approves or
revokes an authorisation record, classifies an environment, resumes after a
stop, accepts a risk or changes a finding.

The server refuses a service credential and an agent's token on those routes
anyway (``orchestrator/tests/test_security_api.py``). This test keeps the
tool from being added in the first place.
"""

import inspect
from pathlib import Path

from mcp_server import registry, tools
from payprobe_common import agent_toolkit

#: a tool whose name holds one of these would act on the security module.
#: "stop_all" is not in the list: ``stop_all_load_workers`` is an older tool
#: that stops load workers. The module's own stop-all is caught by its route.
FORBIDDEN_WORDS = (
    "security",
    "authorisation",
    "authorization",
    "classif",
    "finding",
    "risk",
    "retest",
)
#: the module's routes, as a tool would have to call them
FORBIDDEN_PATHS = ("/security", "/classification")
PACKAGES = Path(__file__).resolve().parents[2]


def _hits(names) -> list[str]:
    return sorted(n for n in names if any(word in n.lower() for word in FORBIDDEN_WORDS))


def test_the_mcp_registry_has_no_security_tool():
    assert _hits(name for name, _title, _hints in registry.TOOL_SPECS) == []


def test_the_mcp_tool_module_has_no_security_function():
    public = [n for n, fn in vars(tools).items() if inspect.isfunction(fn)]
    assert _hits(public) == []


def test_the_agent_toolkit_has_no_security_tool():
    assert agent_toolkit.REGISTRY, "the toolkit registry is empty: this test would prove nothing"
    assert _hits(agent_toolkit.REGISTRY) == []


def test_no_tool_layer_calls_a_security_route():
    """A tool under another name would still have to name the route."""
    sources = [
        PACKAGES / "mcp-server/mcp_server/tools.py",
        PACKAGES / "mcp-server/mcp_server/server.py",
        PACKAGES / "mcp-server/mcp_server/prompts.py",
        PACKAGES / "payprobe_common/agent_toolkit.py",
        PACKAGES / "payprobe_common/rest_backend.py",
    ]
    for path in sources:
        text = path.read_text()
        for route in FORBIDDEN_PATHS:
            assert route not in text, f"{path.name} names {route}"


def test_the_check_would_catch_a_tool_that_was_added():
    assert _hits(["list_runs", "start_security_run", "approve_authorisation"]) == [
        "approve_authorisation",
        "start_security_run",
    ]
