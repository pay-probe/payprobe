"""No model uploads a contract or fills a collection from one (ADR-0022
Decision 41).

``PUT`` and ``DELETE /connections/{name}/contract`` and
``POST /connections/{name}/contract/requests`` are a person's controls on the
Services page. The last one writes named actions on a connection and creates
scenarios with no journal entry, so a tool over it would be an assistant
write that cannot be reverted (invariant 2). A model reads the result through
``get_service``: the counts on each interface.

The test reads the sources of every tool layer: a tool under any name would
have to name the route.
"""

from pathlib import Path

from mcp_server import registry
from payprobe_common import agent_toolkit

ROUTE = "/contract"
PACKAGES = Path(__file__).resolve().parents[2]
SOURCES = (
    "mcp-server/mcp_server/tools.py",
    "mcp-server/mcp_server/server.py",
    "mcp-server/mcp_server/prompts.py",
    "payprobe_common/agent_toolkit.py",
    "payprobe_common/rest_backend.py",
    "scenario-service/api/agent_tools.py",
)


def test_no_tool_layer_names_a_contract_route():
    for source in SOURCES:
        text = (PACKAGES / source).read_text()
        assert ROUTE not in text, f"{source} names a contract route"


def test_no_registered_tool_writes_a_contract():
    assert agent_toolkit.REGISTRY, "the toolkit registry is empty: this test would prove nothing"
    names = [*agent_toolkit.REGISTRY, *(name for name, _title, _hints in registry.TOOL_SPECS)]
    assert [n for n in names if "contract" in n] == []


def test_the_registry_serves_the_routes_this_test_guards():
    """The text the test looks for is in the path of every contract route."""
    source = (PACKAGES / "scenario-service/api/contract_routes.py").read_text()
    for path in ('"/contracts"', '"/connections/{name}/contract"',
                 '"/connections/{name}/contract/requests"'):
        assert path in source and ROUTE in path
