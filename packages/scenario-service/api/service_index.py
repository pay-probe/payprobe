"""Which scenarios cover which service (ADR-0022, Decisions 9 and 10).

Derived, never stored. A scenario *covers* a service when one of its action
steps reaches a connection that names the service. A step reaches a
connection by the one rule in ``payprobe_common.connection_resolution`` (the
rule the orchestrator applies when it builds a run): its pick, a group's
members, or the default connection of its type. A ``call`` node adds whatever
its sub-scenario covers, marked ``via: "call"``.

A scenario of exactly one step, an action, is a *request* of the service
(Decision 25): the same row, marked ``request`` with the step's ``target``,
``action`` and number of ``checks``. It is not a second kind of record.

The same pass keeps a second view, by connection: which scenarios reach a
connection through their own steps, and how. The delete guard of the tool
layer reads it (``GET /connections/{name}/usage``), so a connection with no
service is in it too.

Limits, stated where a reader would assume otherwise:

* The index is a forecast. It assumes default-connection resolution is on and
  it cannot see an environment's inline adapters. What a run really reached
  is the orchestrator's record.
* An ``http`` node dials the URL typed into the node. It reaches no
  connection, so it covers no service.
* ``via: "call"`` is what the editor shows. A run delivers it only when the
  orchestrator wires sub-scenarios (``PAYPROBE_WIRE_SUB_SCENARIOS=1``, off
  by default, ADR-0022 item 23). Off, the orchestrator wires a scenario's
  own steps only and a step inside a called sub-scenario keeps its catalog
  target. The index cannot see that setting. The run's stamp says what was
  reached.
* The cache lives in this process. The scenario side is checked against the
  database on every read (one aggregate statement), the file-backed
  registries by their in-process revision. Two scenario-service processes
  over one set of registry files were never supported; this adds no new case.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from payprobe_common import connection_resolution as resolution


#: How a step reaches a connection, as bits of one mask per scenario.
_PICK, _GROUP, _DEFAULT = 1, 2, 4
_WAYS = {_PICK: "pick", _GROUP: "group", _DEFAULT: "default"}


@dataclass
class ServiceCoverage:
    """The built index."""

    #: service name -> scenarios that cover it, sorted by scenario name. Each
    #: entry: ``{id, name, test_class, project_id, tags, via, connections,
    #: request}`` and, on a request, ``target``, ``action`` and ``checks``.
    by_service: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: connection name -> scenarios whose own steps reach it, in no order.
    #: Each entry: ``(scenario id, scenario name, ways)``; ``ways`` is a bit
    #: mask of :data:`_WAYS`. Kept raw: the build visits every step of every
    #: scenario, a reader asks for one connection (:meth:`for_connection`).
    by_connection: dict[str, list[tuple[str, str, int]]] = field(default_factory=dict)
    #: connection name -> the action steps that reach it, in no order. Each
    #: entry: ``(scenario id, scenario name, action, has payload, is request)``.
    #: The contract view reads it to say which operations a step already
    #: calls (Decision 38).
    steps_by_connection: dict[str, list[tuple[str, str, str, bool, bool]]] = field(
        default_factory=dict
    )
    #: Active scenarios read.
    scenarios: int = 0
    #: Wall time of the build, milliseconds.
    build_ms: float = 0.0

    def for_service(self, name: str) -> list[dict[str, Any]]:
        return self.by_service.get(name, [])

    def count(self, name: str) -> int:
        return len(self.by_service.get(name, ()))

    def requests(self, name: str) -> int:
        """How many of the covering scenarios are requests."""
        return sum(1 for e in self.by_service.get(name, ()) if e["request"])

    def for_connection(self, name: str) -> list[dict[str, Any]]:
        """The scenarios whose own steps reach ``name``, sorted by scenario
        name: ``{id, name, how}``. ``how`` lists the ways, from ``pick`` (a
        step names it), ``group`` (a step names a group it is a member of)
        and ``default`` (a step with no pick resolves to it)."""
        rows = sorted(self.by_connection.get(name, ()), key=lambda r: (r[1].lower(), r[0]))
        return [
            {"id": sid, "name": title,
             "how": sorted(label for bit, label in _WAYS.items() if ways & bit)}
            for sid, title, ways in rows
        ]


def request_mark(document: dict[str, Any]) -> dict[str, Any]:
    """The request mark of a scenario document: ``{"request": False}``, or for
    a scenario of exactly one step that is an action, ``{"request": True,
    "target", "action", "checks"}``. ``target`` is the catalog target the step
    was saved with; a run re-points it at the connection."""
    steps = document.get("steps") or []
    if len(steps) != 1 or not resolution.is_action(steps[0]):
        return {"request": False}
    step = steps[0]
    return {
        "request": True,
        "target": str(step.get("target") or ""),
        "action": str(step.get("action") or ""),
        "checks": len(step.get("assertions") or []),
    }


def build_coverage(
    scenarios: list[dict[str, Any]],
    connections: dict[str, dict[str, Any]],
    groups: dict[str, dict[str, Any]],
) -> ServiceCoverage:
    """Pure build: ``scenarios`` are ``{"id", "project_id", "document"}`` rows,
    ``connections`` is name -> document, ``groups`` is name-or-id -> document."""
    started = time.perf_counter()
    defaults = resolution.defaults_by_type(
        {**doc, "name": name} for name, doc in connections.items()
    )
    direct: dict[str, set[str]] = {}
    calls: dict[str, set[str]] = {}
    by_connection: dict[str, list[tuple[str, str, int]]] = {}
    steps_by_connection: dict[str, list[tuple[str, str, str, bool, bool]]] = {}
    for row in scenarios:
        doc = row["document"]
        ways: dict[str, int] = {}
        steps = doc.get("steps") or []
        is_request = len(steps) == 1 and resolution.is_action(steps[0])
        for step in steps:
            names = resolution.step_connections(step, connections, groups, defaults=defaults)
            if not names:
                continue
            pick = (step.get("config") or {}).get("connection")
            how = _DEFAULT if not pick else _PICK if names == [pick] else _GROUP
            called = (
                row["id"], doc.get("name", ""), str(step.get("action") or ""),
                bool(step.get("payload")), is_request,
            )
            for name in names:
                ways[name] = ways.get(name, 0) | how
                steps_by_connection.setdefault(name, []).append(called)
        direct[row["id"]] = set(ways)
        calls[row["id"]] = resolution.call_ids(doc)
        title = doc.get("name", "")
        for name, mask in ways.items():
            by_connection.setdefault(name, []).append((row["id"], title, mask))

    def reach(sid: str, seen: set[str]) -> set[str]:
        """Connections reached by ``sid`` and by everything it calls."""
        if sid in seen or sid not in direct:
            return set()
        seen.add(sid)
        out = set(direct[sid])
        for callee in calls[sid]:
            out |= reach(callee, seen)
        return out

    def service_of(conn: str) -> str:
        return str(connections.get(conn, {}).get("service") or "")

    by_service: dict[str, list[dict[str, Any]]] = {}
    for row in scenarios:
        sid, doc = row["id"], row["document"]
        own = direct[sid]
        everything = reach(sid, set()) if calls[sid] else own
        per_service: dict[str, set[str]] = {}
        for conn in everything:
            svc = service_of(conn)
            if svc:
                per_service.setdefault(svc, set()).add(conn)
        own_services = {service_of(c) for c in own}
        mark = request_mark(doc)
        for svc, conns in per_service.items():
            by_service.setdefault(svc, []).append(
                {
                    "id": sid,
                    "name": doc.get("name", ""),
                    "test_class": doc.get("test_class", "e2e"),
                    "project_id": row.get("project_id"),
                    "tags": list(doc.get("tags") or []),
                    "via": "direct" if svc in own_services else "call",
                    "connections": sorted(conns),
                    **mark,
                }
            )
    for entries in by_service.values():
        entries.sort(key=lambda e: (e["name"].lower(), e["id"]))
    return ServiceCoverage(
        by_service=by_service,
        by_connection=by_connection,
        steps_by_connection=steps_by_connection,
        scenarios=len(scenarios),
        build_ms=round((time.perf_counter() - started) * 1000, 2),
    )


class ServiceIndex:
    """The cached coverage, rebuilt when a scenario, a connection or a group
    changed since the last build."""

    def __init__(self) -> None:
        self._key: tuple | None = None
        self._coverage = ServiceCoverage()
        self._lock = asyncio.Lock()
        #: How many times the coverage was built (tests, diagnostics).
        self.builds = 0

    async def coverage(self, store, connections, groups) -> ServiceCoverage:
        key = (await store.revision_token(), connections.revision, groups.revision)
        if key == self._key:
            return self._coverage
        async with self._lock:
            if key == self._key:
                return self._coverage
            group_docs: dict[str, dict[str, Any]] = {}
            for g in groups.list():
                doc = g.model_dump()
                if g.name:
                    group_docs[g.name] = doc
                group_docs[g.id] = doc
            self._coverage = build_coverage(
                await store.documents(), connections.docs(), group_docs
            )
            self._key = key
            self.builds += 1
            return self._coverage
