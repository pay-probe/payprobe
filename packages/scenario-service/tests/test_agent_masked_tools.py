"""What a model sees of a connection or an environment (ADR-0021 phase 0
item 1). Both assistants feed tool results straight to the LLM provider, so
the tool layer must never hand out a stored secret. The journal still keeps
the clear `before`: restore has to write it back.

Every secret here is a made-up canary string.
"""
import asyncio
import json
from types import SimpleNamespace

from api.agent_tools import ChangeJournal, ToolContext, dispatch
from api.catalog_store import CatalogStore
from api.connection_store import ConnectionDraft, ConnectionStore
from api.environment_store import EnvironmentDraft, EnvironmentStore
from api.flow_store import StarterFlowStore
from api.format_store import FormatStore
from api.network_flow_store import NetworkFlowStore
from api.participant_flow_store import ParticipantFlowStore
from api.participant_group_store import ParticipantGroupStore
from api.service_index import ServiceIndex
from api.service_store import ServiceStore
from api.store import SQLiteScenarioStore
from api.table_store import TableStore
from api.variable_store import VariableStore
from payprobe_common.agent_toolkit import mask_secrets
from payprobe_common.crypto import MASK_PREFIX, mask_value

SECRET = "canary-api-key-7f3a91"
PASSWORD = "canary-password-22c0de"
ENV_SECRET = "canary-env-secret-9988aa"


def _ctx() -> ToolContext:
    stores = SimpleNamespace(
        connections=ConnectionStore(":memory:"),
        catalog=CatalogStore(":memory:"),
        flows=StarterFlowStore(":memory:"),
        formats=FormatStore(":memory:"),
        tables=TableStore(":memory:"),
        variables=VariableStore(":memory:"),
        environments=EnvironmentStore(":memory:"),
        network_flows=NetworkFlowStore(":memory:"),
        participant_flows=ParticipantFlowStore(":memory:"),
        participant_groups=ParticipantGroupStore(":memory:"),
        # the delete guard reads the registry's index (ADR-0022)
        services=ServiceStore(":memory:"),
        service_index=ServiceIndex(),
        store=SQLiteScenarioStore(":memory:"),
    )
    stores.connections.upsert("acq", ConnectionDraft(
        adapter="http", base_url="http://acq.test", api_key=SECRET,
        auth={"username": "probe", "password": PASSWORD}))
    stores.environments.upsert("uat", EnvironmentDraft(
        name="UAT", adapters={"acq": {"adapter": "http", "api_key": ENV_SECRET}}))
    return ToolContext(stores=stores, journal=ChangeJournal(), run_async=asyncio.run)


def _stored(ctx) -> dict:
    return ctx.stores.connections.get("acq").model_dump()


def test_read_tools_never_return_a_stored_secret():
    ctx = _ctx()
    for tool, args in (("list_connections", {}), ("get_connection", {"name": "acq"}),
                       ("list_environments", {}), ("get_environment", {"name": "uat"})):
        out = dispatch(ctx, tool, args)
        assert out["ok"], out
        text = json.dumps(out)
        assert SECRET not in text and PASSWORD not in text and ENV_SECRET not in text, tool
    got = dispatch(ctx, "get_connection", {"name": "acq"})["result"]
    assert got["api_key"] == mask_value(SECRET)  # the mask a save resolves
    assert got["base_url"] == "http://acq.test"


def test_a_model_can_edit_a_connection_and_keep_its_secrets():
    ctx = _ctx()
    config = dispatch(ctx, "get_connection", {"name": "acq"})["result"]
    config.pop("name")
    config["base_url"] = "http://acq.test:9443"
    out = dispatch(ctx, "upsert_connection", {"name": "acq", "config": config})
    assert out["ok"], out
    assert SECRET not in json.dumps(out) and PASSWORD not in json.dumps(out)
    stored = _stored(ctx)
    assert stored["base_url"] == "http://acq.test:9443"
    assert stored["api_key"] == SECRET and stored["auth"]["password"] == PASSWORD


def test_a_mask_the_model_made_up_is_refused_and_nothing_is_written():
    ctx = _ctx()
    for fake in (MASK_PREFIX + "deadbeef", "<secret:deadbeef>"):
        out = dispatch(ctx, "upsert_connection", {
            "name": "acq", "config": {"adapter": "http", "base_url": "http://x", "api_key": fake}})
        assert out["ok"] is False and out["guardrail"] is True, out
        assert "api_key" in out["error"]
    assert _stored(ctx)["api_key"] == SECRET
    assert ctx.journal.records == []  # refused before anything was journalled


def test_the_journal_keeps_the_clear_before_and_revert_restores_it():
    ctx = _ctx()
    out = dispatch(ctx, "delete_connection", {"name": "acq"})
    assert out["ok"], out
    assert ctx.stores.connections.get("acq") is None
    # the UI view carries no `before`; the persisted record carries the real one
    assert "before" not in ctx.journal.entries()[0]
    assert ctx.journal.dump()[0]["before"]["api_key"] == SECRET
    assert ctx.journal.revert(ctx) == 1
    stored = _stored(ctx)
    assert stored["api_key"] == SECRET and stored["auth"]["password"] == PASSWORD


def test_mask_secrets_is_idempotent_and_keeps_an_api_mask():
    once = mask_secrets({"api_key": "clear", "password": mask_value("p"), "host": "h"})
    assert once["api_key"].startswith("<secret:") and once["host"] == "h"
    assert once["password"] == mask_value("p")  # already a mask: left as it is
    assert mask_secrets(once) == once
