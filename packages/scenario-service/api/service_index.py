"""Which scenarios cover which service (ADR-0022, Decisions 9 and 10).

Derived, never stored. A scenario *covers* a service when one of its action
steps reaches a connection that names the service. A step reaches a
connection by the one rule in ``payprobe_common.connection_resolution`` (the
rule the orchestrator applies when it builds a run): its pick, a group's
members, or the default connection of its type. A ``call`` node adds whatever
its sub-scenario covers, marked ``via: "call"``.

Limits, stated where a reader would assume otherwise:

* The index is a forecast. It assumes default-connection resolution is on and
  it cannot see an environment's inline adapters. What a run really reached
  is the orchestrator's record.
* An ``http`` node dials the URL typed into the node. It reaches no
  connection, so it covers no service.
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


@dataclass
class ServiceCoverage:
    """The built index."""

    #: service name -> scenarios that cover it, sorted by scenario name. Each
    #: entry: ``{id, name, test_class, project_id, tags, via, connections}``.
    by_service: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    #: Active scenarios read.
    scenarios: int = 0
    #: Wall time of the build, milliseconds.
    build_ms: float = 0.0

    def for_service(self, name: str) -> list[dict[str, Any]]:
        return self.by_service.get(name, [])

    def count(self, name: str) -> int:
        return len(self.by_service.get(name, ()))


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
    for row in scenarios:
        doc = row["document"]
        reached: set[str] = set()
        for step in doc.get("steps") or []:
            reached.update(
                resolution.step_connections(step, connections, groups, defaults=defaults)
            )
        direct[row["id"]] = reached
        calls[row["id"]] = resolution.call_ids(doc)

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
                }
            )
    for entries in by_service.values():
        entries.sort(key=lambda e: (e["name"].lower(), e["id"]))
    return ServiceCoverage(
        by_service=by_service,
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
