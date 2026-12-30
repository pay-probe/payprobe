"""Routes of the service registry (ADR-0022, Decision 20).

A service record says who a system is. These routes add the derived views:
its interfaces (the connections that name it), the scenarios that cover it
and the services that depend on it. Nothing derived is stored.

No route here returns a secret. An interface is described by adapter type,
direction and a display address built from non-secret keys, with any user
information cut out of a URL. The canary sweep in
``tests/test_secrets_masked.py`` reads these routes too.

A fourth view answers what a request to a connection can be
(:func:`connection_actions`, Decision 28): the step-catalog actions that fit
the connection's type, and the actions the connection itself names. It
returns names and shapes: no address, no header, no SQL.

A fifth view answers "this service changed, what do I run"
(:func:`impact`, Decision 46): the service, every service that depends on
it, and the scenarios that cover any of them.

Many records come and go as one file (Decisions 51 to 57):
``POST /services/import`` reads it, a dry run unless ``apply`` is true, and
``GET /export/services`` writes it. The file's rules live in
``service_import``.

The views are built by plain functions (:func:`summarize`,
:func:`describe`, :func:`connection_usage`, :func:`connection_actions`,
:func:`impact`) over the stores and the index.
The routes call them, and so does the in-process tool backend
(``agent_tools.StoresBackend``), so a model and the portal read one answer.
"""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from models.catalog import ParamSpec, TargetSpec
from payprobe_common import connection_resolution as resolution

from .auth import require_auth
from . import contract_view
from .connection_store import ConnectionStore, type_key
from .service_import import ImportFileError, ImportResult, export_document, run_import
from .service_index import ServiceCoverage, ServiceIndex
from .service_store import (
    LIFECYCLES,
    TIERS,
    BuildDraft,
    OnConflict,
    Service,
    ServiceBuild,
    ServiceCreate,
    ServiceDraft,
    ServiceExists,
    ServiceInUse,
    ServiceStore,
    TooManyBuilds,
    UnknownDependency,
)

#: How far :func:`impact` follows "used by" (Decision 16).
IMPACT_MAX_DEPTH = 5

router = APIRouter(dependencies=[Depends(require_auth)])


# -- response models --------------------------------------------------------------


class ServiceSummary(Service):
    """A service with the counts of its derived views."""

    interfaces: int = 0
    stand_ins: int = 0
    scenarios: int = 0
    #: How many of ``scenarios`` are requests: one step, an action.
    requests: int = 0
    #: Operations of the contracts of its connections, and how many of them
    #: a request or a step already calls (Decision 38). Zero without a contract.
    operations: int = 0
    operations_covered: int = 0
    used_by: int = 0


class ServiceList(BaseModel):
    services: list[ServiceSummary]
    #: Registered services before any filter.
    total: int
    #: Connections that name no service. Shown so the gap is visible.
    unassigned_connections: int
    #: The distinct owners and tags in the registry, for the filter controls.
    owners: list[str]
    tags: list[str]


class EnvironmentAddress(BaseModel):
    environment: str
    address: str
    channel: str = ""


class InterfaceContract(BaseModel):
    """The contract of a connection, as a line (ADR-0022, Decision 39)."""

    title: str = ""
    version: str = ""
    operations: int = 0
    #: Operations a request or a step already calls.
    covered: int = 0
    #: Operations a request calls.
    with_request: int = 0


class ServiceInterface(BaseModel):
    """One connection of a service."""

    connection: str
    adapter: str
    #: Adapter type key (``tcp/iso8583``, ``http``, ``kafka``, ...).
    type: str
    #: ``interface``: outbound, PayProbe calls the service. ``stand_in``:
    #: inbound, PayProbe listens in place of the service.
    role: str
    description: str = ""
    disabled: bool = False
    default: bool = False
    #: Where the connection points by default, and what it carries (a NATS
    #: subject, a Kafka topic). Display text from non-secret keys.
    address: str = ""
    channel: str = ""
    #: The environments whose override changes the address or the channel.
    environments: list[EnvironmentAddress] = Field(default_factory=list)
    #: The contract uploaded for this connection, with its counts, or ``None``.
    contract: InterfaceContract | None = None


class ServiceScenario(BaseModel):
    id: str
    name: str
    test_class: str
    project_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    #: ``direct``: a step of the scenario reaches the service. ``call``: only
    #: a sub-scenario it calls does.
    via: str
    connections: list[str]
    #: A scenario of exactly one step, an action, is a request of the service
    #: (Decision 25). ``target``, ``action`` and ``checks`` describe that step.
    request: bool = False
    target: str | None = None
    action: str | None = None
    checks: int | None = None


class ServiceRef(BaseModel):
    name: str
    title: str = ""
    lifecycle: str = "active"


class ServiceDetail(Service):
    interfaces: list[ServiceInterface]
    scenarios: list[ServiceScenario]
    depends_on_services: list[ServiceRef]
    used_by: list[ServiceRef]


class ImpactService(ServiceRef):
    """One service of an impact set."""

    tier: str = "standard"
    #: Hops from the changed service over "used by". The service itself is 0.
    depth: int = 0
    #: The service it was reached from (the one it depends on); empty at depth 0.
    through: str = ""
    #: Scenarios that cover this service.
    scenarios: int = 0


class ImpactScenario(BaseModel):
    id: str
    name: str
    test_class: str
    project_id: str | None = None
    #: The services of the impact set this scenario covers.
    services: list[str]
    #: ``direct`` when a step of the scenario reaches one of them, ``call``
    #: when only a sub-scenario does (delivered by a run only when the
    #: orchestrator wires sub-scenarios, ADR-0022 item 23).
    via: str
    request: bool = False


class ServiceImpact(BaseModel):
    """What to run when a service changed (Decision 46)."""

    service: str
    #: The depth the walk was allowed.
    depth: int
    #: A dependent exists beyond ``depth`` and is not listed.
    truncated: bool = False
    services: list[ImpactService]
    scenarios: list[ImpactScenario]


class ConnectionUse(BaseModel):
    """One scenario whose own steps reach a connection."""

    id: str
    name: str
    #: The ways it reaches it: ``pick`` (a step names the connection),
    #: ``group`` (a step names a group it is a member of), ``default`` (a step
    #: with no pick resolves to it as the default of its type).
    how: list[str]


class ConnectionUsage(BaseModel):
    """What a delete of this connection would change (ADR-0022, defect 2)."""

    connection: str
    scenarios: list[ConnectionUse]
    total: int


class ConnectionAction(BaseModel):
    """One action a step may send to a connection."""

    #: The catalog target a step names for this action. A run re-points the
    #: step at the connection; the target says which family the step is.
    target: str
    name: str
    label: str = ""
    #: ``connection``: an action the connection itself names (a named action
    #: of an ``http`` connection, a named query of a database probe).
    #: ``catalog``: an action of a step-catalog target that fits its type.
    source: str
    #: The label of the catalog target, for grouping in a picker.
    group: str = ""
    payload_hint: dict[str, str] = Field(default_factory=dict)
    params: list[ParamSpec] = Field(default_factory=list)
    response_fields: list[str] = Field(default_factory=list)
    #: From the connection's contract, when an operation matches the action:
    #: the operation's id, its summary and a sample payload to start from.
    operation: str = ""
    summary: str = ""
    sample: dict[str, Any] | None = None


class ConnectionActions(BaseModel):
    """What a request to this connection can be (ADR-0022, Decision 28)."""

    connection: str
    #: Adapter type key, as the default-connection rule groups connections.
    type: str
    #: ``outbound`` or ``inbound``. A step dials; an inbound connection is a
    #: listener, so a request to it is unusual and the editor says so.
    mode: str
    service: str | None = None
    #: The connection's own actions first, then the catalog's. Empty when no
    #: catalog target fits the type (``grpc``, ``mcp``): the action is then
    #: typed, as the adapter documents it.
    actions: list[ConnectionAction]


# -- dependencies -----------------------------------------------------------------


def get_service_store(request: Request) -> ServiceStore:
    return request.app.state.services


def get_service_index(request: Request) -> ServiceIndex:
    return request.app.state.service_index


async def _coverage(request: Request) -> ServiceCoverage:
    state = request.app.state
    return await state.service_index.coverage(
        state.store, state.connections, state.participant_groups
    )


# -- display helpers ---------------------------------------------------------------


def _without_userinfo(url: str) -> str:
    """``url`` with any ``user:password@`` cut out. A credential typed into a
    base URL is not a secret-named key, so the mask does not catch it."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.username is None and parts.password is None:
        return url
    host = parts.hostname or ""
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    netloc = f"{host}:{port}" if port else host
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _as_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v]
    return []


def interface_address(cfg: dict[str, Any]) -> str:
    """Where a connection points, as display text."""
    url = cfg.get("base_url") or cfg.get("url")
    if isinstance(url, str) and url:
        return _without_userinfo(url)
    target = cfg.get("target")
    if isinstance(target, str) and target:
        return target
    servers = _as_list(cfg.get("bootstrap_servers")) or _as_list(cfg.get("servers"))
    if servers:
        return ", ".join(_without_userinfo(s) if "://" in s else s for s in servers)
    server = cfg.get("server")  # a NATS connection may name a registered cluster
    if isinstance(server, str) and server:
        return server
    host, port = cfg.get("host") or "", cfg.get("port") or 0
    if host and port:
        return f"{host}:{port}"
    if host:
        return str(host)
    return f":{port}" if port else ""


def interface_channel(cfg: dict[str, Any]) -> str:
    """What a broker connection carries: its subject(s) or topic(s)."""
    for key in ("subject", "subjects", "topic", "topics"):
        names = _as_list(cfg.get(key))
        if names:
            return ", ".join(names)
    return ""


def _contract_counts(
    state: Any, coverage: ServiceCoverage, name: str, doc: dict[str, Any]
) -> tuple[int, int, int]:
    """``(operations, covered, with a request)`` of a connection's contract."""
    contracts = getattr(state, "contracts", None)
    contract = contracts.get(name) if contracts is not None else None
    return contract_view.counts(contract, doc, coverage.steps_by_connection.get(name, []))


def _interface_contract(
    state: Any, coverage: ServiceCoverage, name: str, doc: dict[str, Any]
) -> InterfaceContract | None:
    contracts = getattr(state, "contracts", None)
    contract = contracts.get(name) if contracts is not None else None
    if contract is None:
        return None
    total, covered, with_request = contract_view.counts(
        contract, doc, coverage.steps_by_connection.get(name, [])
    )
    return InterfaceContract(
        title=str(contract.get("title") or ""), version=str(contract.get("version") or ""),
        operations=total, covered=covered, with_request=with_request,
    )


def _interface(
    name: str, doc: dict[str, Any], contract: InterfaceContract | None = None
) -> ServiceInterface:
    overrides = doc.get("environment_overrides") or {}
    base = {k: v for k, v in doc.items() if k != "environment_overrides"}
    address, channel = interface_address(base), interface_channel(base)
    environments = []
    for env in sorted(overrides):
        over = overrides[env]
        if not isinstance(over, dict):
            continue
        eff = {**base, **over}
        env_address, env_channel = interface_address(eff), interface_channel(eff)
        if env_address != address or env_channel != channel:
            environments.append(
                EnvironmentAddress(environment=env, address=env_address, channel=env_channel)
            )
    adapter = str(doc.get("adapter") or "tcp")
    return ServiceInterface(
        connection=name,
        adapter=adapter,
        type=type_key(adapter, str(doc.get("protocol") or "iso8583")),
        role="stand_in" if doc.get("mode") == "inbound" else "interface",
        description=str(doc.get("description") or ""),
        disabled=bool(doc.get("disabled")),
        default=bool(doc.get("default")),
        address=address,
        channel=channel,
        environments=environments,
        contract=contract,
    )


def _ref(services: ServiceStore, name: str) -> ServiceRef:
    svc = services.get(name)
    if svc is None:  # cannot happen through the API; a hand-edited file can
        return ServiceRef(name=name, title="", lifecycle="unknown")
    return ServiceRef(name=svc.name, title=svc.title, lifecycle=svc.lifecycle)


def _matches(svc: Service, q: str) -> bool:
    hay = " ".join(
        [svc.name, svc.title, svc.description, svc.owner, svc.contact, *svc.tags]
    ).lower()
    return all(word in hay for word in q.lower().split())


# -- the views ---------------------------------------------------------------------


def summarize(
    state: Any,
    coverage: ServiceCoverage,
    *,
    owner: str | None = None,
    tier: str | None = None,
    lifecycle: str | None = None,
    tag: str | None = None,
    q: str | None = None,
) -> ServiceList:
    """Every service with the counts of its derived views. Filters combine
    with AND. Raises ``ValueError`` for a tier or lifecycle that does not
    exist."""
    if tier and tier not in TIERS:
        raise ValueError(f"tier must be one of {list(TIERS)}")
    if lifecycle and lifecycle not in LIFECYCLES:
        raise ValueError(f"lifecycle must be one of {list(LIFECYCLES)}")
    services: ServiceStore = state.services
    everything = services.list()
    interfaces: dict[str, int] = {}
    stand_ins: dict[str, int] = {}
    operations: dict[str, int] = {}
    covered: dict[str, int] = {}
    unassigned = 0
    for conn, doc in state.connections.docs().items():
        name = doc.get("service")
        if not name:
            unassigned += 1
            continue
        if doc.get("mode") == "inbound":
            stand_ins[name] = stand_ins.get(name, 0) + 1
        else:
            interfaces[name] = interfaces.get(name, 0) + 1
        total, called, _ = _contract_counts(state, coverage, conn, doc)
        if total:
            operations[name] = operations.get(name, 0) + total
            covered[name] = covered.get(name, 0) + called
    out = []
    for svc in everything:
        if owner is not None and svc.owner != owner:
            continue
        if tier and svc.tier != tier:
            continue
        if lifecycle and svc.lifecycle != lifecycle:
            continue
        if tag and tag not in svc.tags:
            continue
        if q and not _matches(svc, q):
            continue
        out.append(
            ServiceSummary(
                **svc.model_dump(),
                interfaces=interfaces.get(svc.name, 0),
                stand_ins=stand_ins.get(svc.name, 0),
                scenarios=coverage.count(svc.name),
                requests=coverage.requests(svc.name),
                operations=operations.get(svc.name, 0),
                operations_covered=covered.get(svc.name, 0),
                used_by=len(services.dependents(svc.name)),
            )
        )
    return ServiceList(
        services=out,
        total=len(everything),
        unassigned_connections=unassigned,
        owners=sorted({s.owner for s in everything if s.owner}),
        tags=sorted({t for s in everything for t in s.tags}),
    )


def describe(state: Any, coverage: ServiceCoverage, name: str) -> ServiceDetail | None:
    """One service with its interfaces, the scenarios that cover it, what it
    depends on and what depends on it. ``None`` when it is not registered."""
    services: ServiceStore = state.services
    svc = services.get(name)
    if svc is None:
        return None
    conn_docs = state.connections.docs()
    return ServiceDetail(
        **svc.model_dump(),
        interfaces=[
            _interface(n, doc, _interface_contract(state, coverage, n, doc))
            for n, doc in sorted(conn_docs.items())
            if doc.get("service") == name
        ],
        scenarios=[ServiceScenario(**entry) for entry in coverage.for_service(name)],
        depends_on_services=[_ref(services, d) for d in svc.depends_on],
        used_by=[_ref(services, d) for d in services.dependents(name)],
    )


def impact(
    state: Any, coverage: ServiceCoverage, name: str, depth: int = IMPACT_MAX_DEPTH
) -> ServiceImpact | None:
    """The service, the services that depend on it (breadth first over "used
    by", ``depth`` hops at most, each visited once so a cycle is harmless)
    and the scenarios that cover any of them. ``None`` when the service is
    not registered."""
    services: ServiceStore = state.services
    if not services.exists(name):
        return None
    depth = max(0, min(int(depth), IMPACT_MAX_DEPTH))
    reached: dict[str, tuple[int, str]] = {name: (0, "")}
    frontier = [name]
    truncated = False
    for hop in range(1, depth + 2):
        following: list[str] = []
        for current in frontier:
            for dependent in services.dependents(current):
                if dependent in reached:
                    continue
                if hop > depth:
                    truncated = True
                    continue
                reached[dependent] = (hop, current)
                following.append(dependent)
        frontier = following
        if not frontier:
            break
    listed = []
    by_scenario: dict[str, dict[str, Any]] = {}
    for svc_name, (hops, through) in sorted(reached.items(), key=lambda kv: (kv[1][0], kv[0])):
        ref = _ref(services, svc_name)
        svc = services.get(svc_name)
        entries = coverage.for_service(svc_name)
        listed.append(ImpactService(
            **ref.model_dump(), tier=svc.tier if svc else "standard",
            depth=hops, through=through, scenarios=len(entries),
        ))
        for entry in entries:
            row = by_scenario.setdefault(str(entry["id"]), {
                "id": str(entry["id"]), "name": entry["name"],
                "test_class": entry["test_class"], "project_id": entry.get("project_id"),
                "services": [], "via": entry["via"], "request": bool(entry.get("request")),
            })
            row["services"].append(svc_name)
            if entry["via"] == "direct":
                row["via"] = "direct"
    return ServiceImpact(
        service=name, depth=depth, truncated=truncated, services=listed,
        scenarios=[
            ImpactScenario(**row)
            for row in sorted(by_scenario.values(), key=lambda r: (r["name"].lower(), r["id"]))
        ],
    )


def connection_usage(state: Any, coverage: ServiceCoverage, name: str) -> ConnectionUsage | None:
    """The scenarios whose own steps reach a connection, by the rule a run
    applies. ``None`` when the connection is not registered."""
    if state.connections.get(name) is None:
        return None
    uses = [ConnectionUse(**entry) for entry in coverage.for_connection(name)]
    return ConnectionUsage(connection=name, scenarios=uses, total=len(uses))


def _own_actions(doc: dict[str, Any], target: str, group: str) -> list[ConnectionAction]:
    """The actions a connection names in its own configuration. Only the
    name, an ``http`` action's method and path (query string cut) and a named
    query's parameter names leave this function."""
    out: list[ConnectionAction] = []
    adapter = str(doc.get("adapter") or "tcp").lower()
    if adapter == "http":
        actions = doc.get("actions")
        for name, spec in sorted(actions.items()) if isinstance(actions, dict) else []:
            spec = spec if isinstance(spec, dict) else {}
            method = str(spec.get("method") or "").upper()
            path = str(spec.get("path") or "").split("?", 1)[0]
            out.append(ConnectionAction(
                target=target, name=str(name), source="connection", group=group,
                label=" ".join(part for part in (method, path) if part) or str(name),
            ))
    elif adapter.startswith("db_probe"):
        queries = doc.get("queries")
        for name, spec in sorted(queries.items()) if isinstance(queries, dict) else []:
            keys = spec.get("params") if isinstance(spec, dict) else None
            out.append(ConnectionAction(
                target=target, name=str(name), source="connection", group=group,
                label=str(name),
                params=[ParamSpec(name=str(k), label=str(k), required=True)
                        for k in (keys if isinstance(keys, list) else [])],
            ))
    return out


def _from_contract(
    state: Any, name: str, doc: dict[str, Any], own: list[ConnectionAction]
) -> None:
    """Give each of the connection's own actions what its contract says about
    the operation it sends: the id, the summary, the parameters and a sample
    payload (Decision 39). Without a contract nothing changes."""
    contracts = getattr(state, "contracts", None)
    contract = contracts.get(name) if contracts is not None else None
    if contract is None or not own:
        return
    by_action = {
        s.action: s.operation
        for s in contract_view.compare(contract, doc, []).operations
        if s.action
    }
    for action in own:
        operation = by_action.get(action.name)
        if operation is None:
            continue
        action.operation = operation["id"]
        action.summary = operation.get("summary") or ""
        action.sample = operation.get("payload") or {}
        action.params = [
            ParamSpec(
                name=p["name"], label=f"{p['name']} ({p['location']})",
                required=bool(p.get("required")),
            )
            for p in operation.get("params") or []
        ]


def connection_actions(
    state: Any, catalog: list[TargetSpec], name: str
) -> ConnectionActions | None:
    """The actions a step may send to a connection: what the connection names
    itself, then the adapter-run actions of every catalog target that fits its
    type (``connection_resolution.targets_for_type``). ``None`` when the
    connection is not registered."""
    doc = state.connections.docs().get(name)
    if doc is None:
        return None
    key = type_key(doc.get("adapter") or "tcp", doc.get("protocol") or "iso8583")
    by_target = {spec.target: spec for spec in catalog}
    fitting = [by_target[t] for t in resolution.targets_for_type(key, list(by_target))]
    # an action with a ``behavior`` of its own is a code, crypto or http node:
    # it runs with no adapter, so it is not a request to a connection.
    fitting = [
        spec for spec in fitting
        if any((a.behavior or {}).get("kind", "adapter") == "adapter" for a in spec.actions)
    ]
    first = fitting[0] if fitting else None
    # a named action runs on this connection whatever the catalog holds; it
    # is filed under the first fitting target, else under the adapter's name.
    own = _own_actions(
        doc,
        first.target if first else str(doc.get("adapter") or "tcp").lower(),
        first.label if first else "",
    )
    _from_contract(state, name, doc, own)
    named = {a.name for a in own}
    listed = list(own)
    for spec in fitting:
        for action in spec.actions:
            if (action.behavior or {}).get("kind", "adapter") != "adapter":
                continue
            if action.name in named:
                continue  # the connection's own action of that name wins
            named.add(action.name)
            listed.append(ConnectionAction(
                target=spec.target, name=action.name, label=action.label,
                source="catalog", group=spec.label,
                payload_hint=action.payload_hint, params=action.params,
                response_fields=action.response_fields,
            ))
    return ConnectionActions(
        connection=name, type=key, mode=str(doc.get("mode") or "outbound"),
        service=doc.get("service") or None, actions=listed,
    )


# -- routes ------------------------------------------------------------------------


@router.get("/services", response_model=ServiceList, operation_id="listServices")
async def list_services(
    request: Request,
    owner: str | None = None,
    tier: str | None = None,
    lifecycle: str | None = None,
    tag: str | None = None,
    q: str | None = None,
) -> ServiceList:
    """Every service with the counts of its derived views. Filters combine
    with AND; ``q`` matches every word against name, title, description,
    owner, contact and tags."""
    try:
        return summarize(
            request.app.state, await _coverage(request),
            owner=owner, tier=tier, lifecycle=lifecycle, tag=tag, q=q,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/services", response_model=Service, status_code=201,
             operation_id="createService")
async def create_service(
    body: ServiceCreate, services: ServiceStore = Depends(get_service_store),
) -> Service:
    draft = ServiceDraft(**body.model_dump(exclude={"name"}))
    try:
        return services.create(body.name, draft)
    except ServiceExists:
        raise HTTPException(409, f"a service named '{body.name}' is already registered")
    except ValueError as exc:  # unknown dependency, self dependency
        raise HTTPException(400, str(exc))


@router.post("/services/import", response_model=ImportResult, operation_id="importServices")
async def import_services(
    request: Request,
    apply: bool = False,
    on_conflict: OnConflict = "fail",
    services: ServiceStore = Depends(get_service_store),
) -> ImportResult:
    """Register many services from one file (Decisions 51 to 55). The body is
    the file: ``{"kind": "payprobe.services", "version": 1, "services": [...]}``,
    each entry the body of ``POST /services``. Nothing is fetched.

    **A dry run unless ``apply`` is true.** The answer lists every entry with
    what the import does with it: ``create``, ``unchanged`` (registered with
    the same fields), and for a name registered with other fields
    ``conflict`` (``on_conflict=fail``, the default), ``skip`` or ``replace``;
    ``invalid`` with the reasons. One ``conflict`` or ``invalid`` entry blocks
    the batch: with ``apply`` that is a 409 (conflicts only) or a 422, the
    same list in ``detail``, and nothing is written. An import never deletes
    a service and never touches a build or a connection.

    The path cannot be mistaken for a service: no ``POST /services/{name}``
    exists, and a service named ``import`` keeps its own GET, PUT and DELETE."""
    raw = await request.body()
    if not raw.strip():
        raise HTTPException(422, "the request body is empty: send the services file")
    try:
        document = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        reason = "nested too deeply" if isinstance(exc, RecursionError) else str(exc)[:200]
        raise HTTPException(422, f"the body is not valid JSON: {reason}")
    try:
        result = run_import(services, document, on_conflict, apply)
    except ImportFileError as exc:
        raise HTTPException(422, f"not a services file: {exc}")
    if apply and not result.applied:
        status = 422 if result.counts["invalid"] else 409
        raise HTTPException(status, result.model_dump())
    return result


@router.get("/export/services", operation_id="exportServices")
async def export_services(
    services: ServiceStore = Depends(get_service_store),
) -> Response:
    """Every service as the file ``POST /services/import`` reads (Decision
    56): name and editable fields, by name. No build, no membership, no
    timestamp. The path is outside ``/services/``, where every one-segment
    name is a service's."""
    doc = export_document(services.list())
    return Response(
        content=json.dumps(doc, indent=2, ensure_ascii=False) + "\n",
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="payprobe-services.json"'},
    )


@router.get("/services/{name}", response_model=ServiceDetail, operation_id="getService")
async def get_service(name: str, request: Request) -> ServiceDetail:
    """One service with its interfaces, the scenarios that cover it, what it
    depends on and what depends on it."""
    detail = describe(request.app.state, await _coverage(request), name)
    if detail is None:
        raise HTTPException(404, f"no service '{name}'")
    return detail


@router.get("/connections/{name}/usage", response_model=ConnectionUsage,
            operation_id="getConnectionUsage")
async def get_connection_usage(name: str, request: Request) -> ConnectionUsage:
    """The scenarios that reach a connection: by a step that picks it, by a
    step that picks a group it is a member of, or as the default connection of
    a step's type. Read by the tool layer before it deletes a connection. It
    lives in this module because it is a view of the same index."""
    usage = connection_usage(request.app.state, await _coverage(request), name)
    if usage is None:
        raise HTTPException(404, f"no connection '{name}'")
    return usage


@router.get("/connections/{name}/actions", response_model=ConnectionActions,
            operation_id="getConnectionActions")
async def get_connection_actions(name: str, request: Request) -> ConnectionActions:
    """The actions a request to this connection can pick from (Decision 28):
    the connection's own named actions or queries, then the step-catalog
    actions of its type. Names and shapes only."""
    found = connection_actions(request.app.state, request.app.state.catalog.merged(), name)
    if found is None:
        raise HTTPException(404, f"no connection '{name}'")
    return found


@router.put("/services/{name}", response_model=Service, operation_id="saveService")
async def save_service(
    name: str, draft: ServiceDraft, services: ServiceStore = Depends(get_service_store),
) -> Service:
    """Update a service. The name never changes; ``title`` is the display
    name. A service is created with ``POST /services``."""
    try:
        return services.update(name, draft)
    except KeyError:
        raise HTTPException(404, f"no service '{name}'")
    except UnknownDependency as exc:
        raise HTTPException(400, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/services/{name}/impact", response_model=ServiceImpact,
            operation_id="getServiceImpact")
async def get_service_impact(
    name: str, request: Request, depth: int = IMPACT_MAX_DEPTH
) -> ServiceImpact:
    """"This service changed, what do I run": the service, the services that
    depend on it (``depth`` hops at most, 5 by default and at most) and the
    scenarios that cover any of them. A run by service with
    ``with_dependents`` runs exactly ``scenarios``."""
    if depth < 0:
        raise HTTPException(400, "depth must be 0 or more")
    found = impact(request.app.state, await _coverage(request), name, depth)
    if found is None:
        raise HTTPException(404, f"no service '{name}'")
    return found


def _declared_by(request: Request) -> str:
    """Who declares a build: the subject of the verified token."""
    auth = getattr(request.state, "auth", None) or {}
    return str(auth.get("sub") or auth.get("email") or "unknown")[:200]


@router.put("/services/{name}/builds/{environment}", response_model=ServiceBuild,
            operation_id="setServiceBuild")
async def set_service_build(
    name: str, environment: str, body: BuildDraft, request: Request,
    services: ServiceStore = Depends(get_service_store),
) -> ServiceBuild:
    """Declare the build of a service deployed in a registered environment
    (Decision 43). A person or the service's deploy pipeline calls it; nothing
    verifies the value against the running system. A run started afterwards
    is stamped with it, and a sign-off of that run names it. The same
    ``version`` and ``source`` again changes nothing."""
    if environment not in request.app.state.environments.names():
        raise HTTPException(
            400, f"no environment '{environment}' in the registry: a build is declared "
                 "for a registered environment")
    try:
        return services.set_build(name, environment, body, _declared_by(request))
    except KeyError:
        raise HTTPException(404, f"no service '{name}'")
    except TooManyBuilds as exc:
        raise HTTPException(400, str(exc))


@router.delete("/services/{name}/builds/{environment}", status_code=204,
               response_class=Response, operation_id="deleteServiceBuild")
async def delete_service_build(
    name: str, environment: str, services: ServiceStore = Depends(get_service_store),
) -> Response:
    """Remove a declared build. The environment need not be registered any
    more, so the key of a renamed or deleted environment can be cleared."""
    try:
        removed = services.delete_build(name, environment)
    except KeyError:
        raise HTTPException(404, f"no service '{name}'")
    if not removed:
        raise HTTPException(404, f"service '{name}' holds no build for '{environment}'")
    return Response(status_code=204)


@router.delete("/services/{name}", status_code=204, response_class=Response,
               operation_id="deleteService")
async def delete_service(
    name: str, request: Request, services: ServiceStore = Depends(get_service_store),
) -> Response:
    """Delete a service. A 409 while a connection names it or another service
    depends on it; the answer lists both. Nothing is cascaded."""
    conns: ConnectionStore = request.app.state.connections
    try:
        services.delete(name, [c.name for c in conns.in_service(name)])
    except KeyError:
        raise HTTPException(404, f"no service '{name}'")
    except ServiceInUse as exc:
        raise HTTPException(
            409,
            {
                "message": f"service '{name}' is still referenced; clear these first",
                "connections": exc.connections,
                "services": exc.services,
            },
        )
    return Response(status_code=204)
