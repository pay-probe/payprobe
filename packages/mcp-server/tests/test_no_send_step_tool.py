"""No model sends a single step (ADR-0022 Decision 31).

``POST /playground/send-step`` runs one step of a scenario draft against a
named environment and keeps no run record. It is a person's button on the
Services page. A model that should run something starts a run, which leaves
a record, a stamp and a board row; the MCP tool ``playground_execute``
(ADR-0007) is older and is not this route.

The test reads the sources of every tool layer: a tool under any name would
have to name the route.
"""

from pathlib import Path

from mcp_server import registry
from payprobe_common import agent_toolkit

ROUTE = "send-step"
PACKAGES = Path(__file__).resolve().parents[2]
SOURCES = (
    "mcp-server/mcp_server/tools.py",
    "mcp-server/mcp_server/server.py",
    "mcp-server/mcp_server/prompts.py",
    "payprobe_common/agent_toolkit.py",
    "payprobe_common/rest_backend.py",
    "scenario-service/api/agent_tools.py",
)


def test_no_tool_layer_names_the_send_route():
    for source in SOURCES:
        text = (PACKAGES / source).read_text()
        assert ROUTE not in text and "send_step" not in text, f"{source} names the Send route"


def test_no_registered_tool_is_a_send():
    assert agent_toolkit.REGISTRY, "the toolkit registry is empty: this test would prove nothing"
    names = [*agent_toolkit.REGISTRY, *(name for name, _title, _hints in registry.TOOL_SPECS)]
    assert [n for n in names if "send_step" in n or "send_request" in n] == []


def test_the_orchestrator_serves_the_route_this_test_guards():
    """The name the test looks for is the name of the route."""
    source = (PACKAGES / "orchestrator/api/main.py").read_text()
    assert f'@app.post("/playground/{ROUTE}")' in source
