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


# -- ADR-0022 Decision 49: no model declares a build -----------------------------------

BUILD_ROUTE = "/builds"


def test_no_tool_layer_names_a_build_route():
    """A declared build enters the hash of a sign-off. A person or the
    service's deploy pipeline declares it; a model reads it in
    ``get_service``."""
    for source in SOURCES:
        text = (PACKAGES / source).read_text()
        assert BUILD_ROUTE not in text, f"{source} names a build route"


#: tools with "build" in the name that declare nothing: they encode a message
ENCODERS = {"iso8583_build", "iso8583_tlv_build"}


def test_no_registered_tool_declares_a_build():
    names = [*agent_toolkit.REGISTRY, *(name for name, _title, _hints in registry.TOOL_SPECS)]
    assert [n for n in names if "build" in n and n not in ENCODERS] == []


def test_the_registry_serves_the_build_routes_this_test_guards():
    source = (PACKAGES / "scenario-service/api/service_routes.py").read_text()
    assert '"/services/{name}/builds/{environment}"' in source


# -- ADR-0022 Decision 57: no model imports services -----------------------------------

IMPORT_ROUTE = "/services/import"


def test_no_tool_layer_names_the_services_import_route():
    """One call writes up to 500 service records, with no journal entry: an
    assistant write that could not be reverted (invariant 2). A person
    imports; a model reads the result with ``list_services``."""
    for source in SOURCES:
        text = (PACKAGES / source).read_text()
        assert IMPORT_ROUTE not in text, f"{source} names the services import route"


def test_no_registered_tool_imports_services():
    names = [*agent_toolkit.REGISTRY, *(name for name, _title, _hints in registry.TOOL_SPECS)]
    assert [n for n in names if "service" in n and "import" in n] == []
    assert [n for n in names if "service" in n and n not in ("list_services", "get_service")
            and not n.startswith(("get_service_", "list_service_"))] == [], (
        "a new tool with 'service' in its name: if it writes a service record, "
        "ADR-0022 T5 forbids it")


def test_the_registry_serves_the_import_route_this_test_guards():
    source = (PACKAGES / "scenario-service/api/service_routes.py").read_text()
    assert f'"{IMPORT_ROUTE}"' in source
