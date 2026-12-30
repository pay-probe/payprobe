"""Which connection a scenario step reaches (ADR-0022, Decision 10).

One home for the rule, with two callers:

* the orchestrator, when it builds a run (``_attach_connections``,
  ``_attach_groups``), and
* the service registry index in scenario-service, which answers "which
  scenarios cover this service" without running anything.

The rule, as the run applies it:

1. An action step's pick is ``step.config.connection``. It names a
   participant group (the step reaches every enabled member) or a connection.
2. An action step with no pick resolves to the default connection of its
   adapter type, when that type has one.
3. Every other node kind reaches no connection. An ``http`` node dials the URL
   typed into the node, a ``call`` node reaches whatever its sub-scenario's
   steps reach (see :func:`call_ids`).

The index is a forecast: it assumes default-connection resolution is on (the
default) and it cannot see an environment's inline adapters. The orchestrator
applies the rule to the steps of a ``call`` sub-scenario only with
``PAYPROBE_WIRE_SUB_SCENARIOS`` on (off by default). The record of
what a run reached is written by the orchestrator, with its real flags.

Pure functions over plain dicts. No I/O, no service imports.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


#: The words a refused connection save carries when it names a service the
#: registry does not hold (ADR-0022). The store writes them and the change
#: journal's restore reads them, through either backend, so they live here.
UNKNOWN_SERVICE_PHRASE = "in the service registry"


def conn_type_key(adapter: str | None, protocol: str | None) -> str:
    """Adapter-type grouping key of a connection: the TCP adapter's two wire
    protocols are distinct types, every other adapter is one type."""
    a = (adapter or "tcp").lower()
    if a == "tcp":
        return f"tcp/{(protocol or 'iso8583').lower()}"
    return a


def target_type_key(target: str | None) -> str:
    """The adapter type a bare catalog target resolves to (mirrors the worker
    registry families and the portal's ``targetFamily``)."""
    t = (target or "").lower()
    if t in ("hsm", "hsm_tcp"):
        return "tcp/header_echo"
    if t == "grpc":
        return "grpc"
    if t in ("http", "rest_pay"):
        return "http"
    if t.startswith("db_probe"):
        return t
    if t == "payshield":
        return "payshield"
    if t in ("nats", "kafka"):
        # broker families (ADR-0006, ADR-0015) default to their own connection
        # type; before 2026-12-02 an unbound nats step fell through to ISO 8583.
        return t
    if t in ("insight", "mcp"):
        # adapters of their own (ADR-0005, ADR-0009). Before 2026-12-27 a bare
        # ``insight`` step fell through to the default ISO 8583 connection.
        return t
    return "tcp/iso8583"  # tcp_iso8583, switch, acquirer, tcp, ...


def type_family(type_key: str) -> str:
    """The pick family of an adapter type: the steps a connection of this
    type can serve when a step picks it. Wider than the type key, which only
    answers "whose default is this": a payShield connection is not the
    default of a bare ``hsm`` step, and an ``hsm`` step may still pick it
    (the portal's ``familyOfConnection`` draws the same families)."""
    if type_key in ("tcp/header_echo", "payshield", "hsm_client"):
        return "header_echo"
    if type_key.startswith("tcp/"):
        return "iso8583"
    if type_key.startswith("db_probe"):
        return "db"
    return type_key


def targets_for_type(type_key: str, targets: Iterable[str]) -> list[str]:
    """The inverse of :func:`target_type_key`: of ``targets`` (catalog target
    names), those whose steps a connection of ``type_key`` can serve, in the
    order given. ``type_key`` is :func:`conn_type_key` of the connection."""
    family = type_family(type_key)
    return [t for t in targets if type_family(target_type_key(t)) == family]


def is_action(step: Mapping[str, Any]) -> bool:
    return step.get("kind", "action") == "action"


def step_pick(step: Mapping[str, Any]) -> str | None:
    """The connection or group an action step selected in the editor, or
    ``None`` (also ``None`` for every other node kind)."""
    if not is_action(step):
        return None
    pick = (step.get("config") or {}).get("connection")
    return str(pick) if pick else None


def defaults_by_type(connections: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The default connection per adapter type, from connection documents that
    carry their ``name``. The store keeps one default per type at most; if a
    hand-edited file holds two, the later one in iteration order wins, the
    same way for both callers."""
    out: dict[str, Mapping[str, Any]] = {}
    for doc in connections:
        if doc.get("default") and doc.get("name"):
            out[conn_type_key(doc.get("adapter"), doc.get("protocol"))] = doc
    return out


def default_for(
    step: Mapping[str, Any], defaults: Mapping[str, Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    """The default connection an unbound action step resolves to, or ``None``
    (not an action, already bound, or no default for its type)."""
    if not is_action(step) or step_pick(step):
        return None
    return defaults.get(target_type_key(step.get("target")))


def group_members(
    group: Mapping[str, Any], connections: Mapping[str, Mapping[str, Any]]
) -> list[str]:
    """The member connections a group adapter is built from: registered and
    not administratively disabled, in member order."""
    out: list[str] = []
    for m in group.get("members") or []:
        name = (m or {}).get("connection")
        doc = connections.get(name) if name else None
        if doc is None or doc.get("disabled"):
            continue
        if name not in out:
            out.append(name)
    return out


def step_connections(
    step: Mapping[str, Any],
    connections: Mapping[str, Mapping[str, Any]],
    groups: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    defaults: Mapping[str, Mapping[str, Any]] | None = None,
    default_resolution: bool = True,
) -> list[str]:
    """Names of the registered connections ``step`` reaches.

    ``connections`` is keyed by connection name, ``groups`` by group name and
    id (both spellings, as the orchestrator indexes them). ``defaults`` is
    :func:`defaults_by_type` of the same connections; pass it when resolving
    many steps. An empty list means the step reaches no registered
    connection: a control node, an ``http`` node, a pick that names nothing
    in the registry, or a bare step whose type has no default.
    """
    if not is_action(step):
        return []
    pick = step_pick(step)
    if pick:
        group = (groups or {}).get(pick)
        if group is not None:
            members = group_members(group, connections)
            if members:  # a group with no usable member builds no adapter
                return members
        return [pick] if pick in connections else []
    if not default_resolution:
        return []
    if defaults is None:
        defaults = defaults_by_type(
            {**doc, "name": name} for name, doc in connections.items()
        )
    doc = default_for(step, defaults)
    return [str(doc["name"])] if doc else []


def call_ids(scenario: Mapping[str, Any]) -> set[str]:
    """Scenario ids referenced by this scenario's ``call`` nodes."""
    out: set[str] = set()
    for s in scenario.get("steps") or []:
        if s.get("kind") == "call":
            sid = (s.get("config") or {}).get("scenario_id")
            if sid:
                out.add(str(sid))
    return out
