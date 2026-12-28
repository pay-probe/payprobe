"""Routes of the contracts of connections (ADR-0022, Decisions 33 to 41).

A contract is uploaded, never fetched: no route here opens a socket. The
upload is read as a stream under the 2 MiB bound and parsed off the event
loop. What a route returns was read from the document by
``contract_openapi``: no server host, no security scheme, no sample value
under a secret-named key. The canary sweep in ``tests/test_secrets_masked.py``
reads the GET routes.

``POST /connections/{name}/contract/requests`` is the one route that writes
outside the contract store: it adds the named actions a connection lacks and
creates requests (one-step scenarios) through the scenario store's own
validation and create. No tool for models calls a route of this module.
"""
from __future__ import annotations

import asyncio
from typing import Any, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from payprobe_common import connection_resolution as resolution
from pydantic import BaseModel, Field

from models.scenario import ScenarioDraft, validate_scenario

from . import contract_openapi, contract_view
from .auth import require_auth
from .connection_store import type_key
from .contract_store import ContractStore, changes
from .service_routes import _coverage
from .store import ProjectNotFound

log = structlog.get_logger("scenario-service.contracts")

router = APIRouter(dependencies=[Depends(require_auth)])

#: Requests one call of ``POST .../contract/requests`` creates at most.
MAX_CREATED = 200
#: Operation ids listed in one answer field.
MAX_LISTED = 100


# -- response models --------------------------------------------------------------


class ContractParam(BaseModel):
    name: str
    #: ``path``, ``query``, ``header`` or ``cookie``.
    location: str
    required: bool = False
    type: str = "string"


class ScenarioRef(BaseModel):
    id: str
    name: str


class ContractOperation(BaseModel):
    """One operation of a contract, compared with its connection."""

    #: The method and the path template as the document writes them.
    id: str
    #: The action name the operation proposes.
    name: str
    method: str
    path: str
    summary: str = ""
    tag: str = ""
    deprecated: bool = False
    params: list[ContractParam] = Field(default_factory=list)
    #: ``none``, ``json``, ``form`` or ``other``.
    body: str = "none"
    responses: list[str] = Field(default_factory=list)
    #: Why the operation is limited or not offered, in one sentence.
    issue: str = ""
    #: False when no request can be made from it.
    offered: bool = True
    #: The connection's own action that sends it, or ``None``.
    action: str | None = None
    #: ``request``: a one-step scenario calls it. ``scenario``: only a step
    #: of a longer scenario does. ``none``: nothing calls it.
    state: Literal["request", "scenario", "none"] = "none"
    requests: list[ScenarioRef] = Field(default_factory=list)
    scenarios: list[ScenarioRef] = Field(default_factory=list)


class UnmatchedAction(BaseModel):
    """An action of the connection that matches no operation."""

    name: str
    #: The method and the path it sends.
    label: str
    #: How many steps call it.
    steps: int = 0


class LostAction(BaseModel):
    """An action name that steps use and the connection does not hold. Such
    a step is sent to the base URL, not to the operation it was made for."""

    name: str
    #: What the adapter sends for it: ``POST /`` or ``GET /``.
    sends: str
    steps: int = 0
    requests: list[ScenarioRef] = Field(default_factory=list)
    #: The operation of the contract that proposes this name, when one does:
    #: adding it writes the action again.
    operation: str | None = None


class ContractSummary(BaseModel):
    connection: str
    kind: str = "openapi"
    title: str = ""
    version: str = ""
    openapi: str = ""
    file_name: str = ""
    sha256: str = ""
    size: int = 0
    uploaded_at: str = ""
    uploaded_by: str = ""
    #: The path part of each server URL of the document. The connection's
    #: ``base_url`` is what a request is sent to; this is shown beside it.
    server_paths: list[str] = Field(default_factory=list)
    operation_count: int = 0
    covered: int = 0
    with_request: int = 0
    #: True when no connection of this name is registered (Decision 40).
    orphan: bool = False


class ContractView(ContractSummary):
    operations: list[ContractOperation] = Field(default_factory=list)
    unmatched_actions: list[UnmatchedAction] = Field(default_factory=list)
    lost_actions: list[LostAction] = Field(default_factory=list)


class ContractChanges(BaseModel):
    """What an upload changed against the contract it replaced. Each list
    holds 100 ids at most; the counts are whole."""

    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    changed: list[str] = Field(default_factory=list)
    added_count: int = 0
    removed_count: int = 0
    changed_count: int = 0
    #: True when a contract was replaced, false on a first upload.
    replaced: bool = False


class ContractUploaded(ContractView):
    changes: ContractChanges


class ContractList(BaseModel):
    contracts: list[ContractSummary]


class AddRequests(BaseModel):
    """Which operations to add to the collection."""

    operations: list[str] = Field(default_factory=list, max_length=MAX_CREATED)
    #: Every offered operation of the contract.
    all: bool = False
    project_id: str | None = None


class CreatedRequest(BaseModel):
    id: str
    name: str
    operation: str


class NotAdded(BaseModel):
    operation: str
    reason: str


class AddedRequests(BaseModel):
    #: Named actions written on the connection.
    actions_added: list[str] = Field(default_factory=list)
    requests_created: list[CreatedRequest] = Field(default_factory=list)
    #: Operations that already had a request.
    existing: int = 0
    #: Operations no request can be made from, with the reason.
    skipped: list[NotAdded] = Field(default_factory=list)
    #: Operations whose request could not be saved, with the reason.
    failed: list[NotAdded] = Field(default_factory=list)
    #: Operations left for another call (200 requests a call at most).
    remaining: int = 0


# -- the views ---------------------------------------------------------------------


def _refs(found: dict[str, str]) -> list[ScenarioRef]:
    return [
        ScenarioRef(id=sid, name=name)
        for sid, name in sorted(found.items(), key=lambda kv: (kv[1].lower(), kv[0]))
    ]


def _summary(
    contract: dict[str, Any], compared: contract_view.Compared, orphan: bool
) -> dict[str, Any]:
    return {
        **{k: contract.get(k) for k in (
            "connection", "kind", "title", "version", "openapi", "file_name",
            "sha256", "size", "uploaded_at", "uploaded_by", "server_paths",
        ) if contract.get(k) is not None},
        "operation_count": len(compared.operations),
        "covered": compared.covered,
        "with_request": compared.with_request,
        "orphan": orphan,
    }


def describe_contract(state: Any, coverage: Any, name: str) -> ContractView | None:
    """The contract of a connection, compared with it. ``None`` when the
    connection has none."""
    contract = state.contracts.get(name)
    if contract is None:
        return None
    doc = state.connections.docs().get(name)
    compared = contract_view.compare(
        contract, doc, coverage.steps_by_connection.get(name, [])
    )
    return ContractView(
        **_summary(contract, compared, orphan=doc is None),
        operations=[
            ContractOperation(
                **{k: s.operation.get(k) for k in (
                    "id", "name", "method", "path", "summary", "tag", "deprecated",
                    "params", "body", "responses", "issue", "offered",
                )},
                action=s.action,
                state=s.state,
                requests=_refs(s.requests),
                scenarios=_refs(s.scenarios),
            )
            for s in compared.operations
        ],
        unmatched_actions=[
            UnmatchedAction(name=n, label=label, steps=steps)
            for n, label, steps in compared.unmatched
        ],
        lost_actions=[
            LostAction(
                name=gone.name, sends=gone.sends, steps=gone.steps,
                requests=_refs(gone.requests),
                operation=next(
                    (s.operation["id"] for s in compared.operations
                     if s.action is None and s.operation.get("name") == gone.name
                     and s.operation.get("offered", True)),
                    None,
                ),
            )
            for gone in compared.lost
        ],
    )


def list_contracts_view(state: Any, coverage: Any) -> ContractList:
    docs = state.connections.docs()
    out = []
    for name in state.contracts.connections():
        contract = state.contracts.get(name)
        if contract is None:  # deleted between the two reads
            continue
        compared = contract_view.compare(
            contract, docs.get(name), coverage.steps_by_connection.get(name, [])
        )
        out.append(ContractSummary(**_summary(contract, compared, orphan=name not in docs)))
    return ContractList(contracts=out)


# -- helpers -----------------------------------------------------------------------


def get_contract_store(request: Request) -> ContractStore:
    return request.app.state.contracts


def _http_connection(request: Request, name: str) -> dict[str, Any]:
    """The stored document of an ``http`` connection, or the refusal."""
    doc = request.app.state.connections.docs().get(name)
    if doc is None:
        raise HTTPException(404, f"no connection '{name}'")
    adapter = str(doc.get("adapter") or "tcp").lower()
    if adapter != "http":
        key = type_key(adapter, str(doc.get("protocol") or "iso8583"))
        raise HTTPException(
            400,
            f"a contract is read for an http connection; '{name}' is {key}",
        )
    return doc


async def _read_bounded(request: Request) -> bytes:
    """The request body, refused past the bound while it is read. A
    ``Content-Length`` header is not trusted to say how much will come."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > contract_openapi.MAX_BYTES:
            raise HTTPException(
                413, f"a contract is {contract_openapi.MAX_BYTES} bytes at most"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _who(request: Request) -> str:
    auth = getattr(request.state, "auth", None) or {}
    return str(auth.get("username") or auth.get("sub") or "")


def _target(request: Request, doc: dict[str, Any]) -> str:
    """The catalog target a request to this connection names: the first one
    that fits its type, as ``GET /connections/{name}/actions`` files the
    connection's own actions."""
    adapter = str(doc.get("adapter") or "tcp").lower()
    key = type_key(adapter, str(doc.get("protocol") or "iso8583"))
    for spec in request.app.state.catalog.merged():
        if resolution.targets_for_type(key, [spec.target]) and any(
            (a.behavior or {}).get("kind", "adapter") == "adapter" for a in spec.actions
        ):
            return spec.target
    return adapter


def _request_draft(
    connection: str, target: str, action: str, operation: dict[str, Any]
) -> ScenarioDraft:
    """The one-step scenario of an operation: the shape the request editor
    saves (``scenarioOf`` in the portal's ``request.models.ts``)."""
    name = operation.get("summary") or operation["id"]
    assertions = []
    if operation.get("status"):
        assertions.append(
            {"field": "status_code", "operator": "eq", "expected": operation["status"]}
        )
    return ScenarioDraft(
        name=str(name)[:200],
        description=f"{operation['id']} of the contract of '{connection}'.",
        test_class="component",
        timeout_ms=30000,
        steps=[
            {
                "id": "step_001",
                "kind": "action",
                "target": target,
                "action": action,
                "payload": operation.get("payload") or {},
                "assertions": assertions,
                "config": {"connection": connection},
            }
        ],
    )


# -- routes ------------------------------------------------------------------------


@router.get("/contracts", response_model=ContractList, operation_id="listContracts")
async def list_contracts(request: Request) -> ContractList:
    """Every stored contract with its counts. ``orphan`` marks one whose
    connection is not registered."""
    return list_contracts_view(request.app.state, await _coverage(request))


@router.get("/connections/{name}/contract", response_model=ContractView,
            operation_id="getConnectionContract")
async def get_contract(name: str, request: Request) -> ContractView:
    """The contract of a connection: its operations, which of the
    connection's actions sends each, and which scenarios call each."""
    found = describe_contract(request.app.state, await _coverage(request), name)
    if found is None:
        raise HTTPException(404, f"no contract for connection '{name}'")
    return found


@router.put("/connections/{name}/contract", response_model=ContractUploaded,
            operation_id="uploadConnectionContract")
async def upload_contract(
    name: str, request: Request, file_name: str = "",
    contracts: ContractStore = Depends(get_contract_store),
) -> ContractUploaded:
    """Upload an OpenAPI 3 document (JSON or YAML) as the raw request body,
    2 MiB at most. It replaces an earlier contract of the connection; the
    answer lists the operations added, removed and changed. Nothing is
    fetched: a ``$ref`` outside the document is not followed."""
    _http_connection(request, name)
    raw = await _read_bounded(request)

    def read() -> dict[str, Any]:
        return contract_openapi.parse_openapi(contract_openapi.load_document(raw))

    try:
        parsed = await asyncio.to_thread(read)
    except contract_openapi.ContractError as exc:
        raise HTTPException(400, f"The contract was not read: {exc}.")
    stored, previous = contracts.put(
        name, parsed, raw, file_name=file_name, uploaded_by=_who(request)
    )
    diff = changes(previous, stored)
    view = describe_contract(request.app.state, await _coverage(request), name)
    assert view is not None  # stored a moment ago
    return ContractUploaded(
        **view.model_dump(),
        changes=ContractChanges(
            **{k: v[:MAX_LISTED] for k, v in diff.items()},
            added_count=len(diff["added"]),
            removed_count=len(diff["removed"]),
            changed_count=len(diff["changed"]),
            replaced=previous is not None,
        ),
    )


@router.delete("/connections/{name}/contract", status_code=204, response_class=Response,
               operation_id="deleteConnectionContract")
async def delete_contract(
    name: str, contracts: ContractStore = Depends(get_contract_store),
) -> Response:
    """Delete a contract. The connection's actions and every request made
    from the contract stay. Works for an orphan too."""
    try:
        contracts.delete(name)
    except KeyError:
        raise HTTPException(404, f"no contract for connection '{name}'")
    return Response(status_code=204)


@router.post("/connections/{name}/contract/requests", response_model=AddedRequests,
             operation_id="addContractRequests")
async def add_requests(name: str, body: AddRequests, request: Request) -> AddedRequests:
    """Add operations of the contract to the collection (Decision 36). For
    each one it makes sure the connection holds an action that sends it and
    that a request of that action exists. A second call changes nothing."""
    state = request.app.state
    doc = _http_connection(request, name)
    contract = state.contracts.get(name)
    if contract is None:
        raise HTTPException(404, f"no contract for connection '{name}'")
    if not body.all and not body.operations:
        raise HTTPException(400, "name the operations to add, or set all")
    by_id = {o["id"]: o for o in contract.get("operations") or []}
    unknown = [i for i in body.operations if i not in by_id]
    if unknown:
        raise HTTPException(
            400,
            {"message": "the contract holds no such operation", "operations": unknown[:10]},
        )
    if body.project_id:  # refused before anything is written
        try:
            await state.store.get_project(body.project_id)
        except ProjectNotFound:
            raise HTTPException(404, f"project '{body.project_id}' not found")
    wanted = list(by_id) if body.all else list(dict.fromkeys(body.operations))
    out = AddedRequests()
    chosen: list[dict[str, Any]] = []
    for op_id in wanted:
        operation = by_id[op_id]
        if operation.get("offered", True):
            chosen.append(operation)
        elif not body.all or len(out.skipped) < MAX_LISTED:
            out.skipped.append(NotAdded(operation=op_id, reason=operation.get("issue") or ""))

    # 1. the actions the connection lacks
    steps = (await _coverage(request)).steps_by_connection.get(name, [])
    compared = {s.operation["id"]: s for s in contract_view.compare(contract, doc, steps).operations}
    held = contract_view.own_actions(doc)
    to_add: dict[str, dict[str, Any]] = {}
    for operation in chosen:
        if compared[operation["id"]].action:
            continue
        action, n = operation["name"], 1
        while action in held or action in to_add:
            n += 1
            action = f"{operation['name'][:76]}_{n}"
        to_add[action] = operation["action"]
    if to_add:
        out.actions_added = state.connections.add_actions(name, to_add)
        doc = _http_connection(request, name)

    # 2. the requests, compared again: an action that was missing a moment
    # ago may be what an existing request already names
    steps = (await _coverage(request)).steps_by_connection.get(name, [])
    compared = {s.operation["id"]: s for s in contract_view.compare(contract, doc, steps).operations}
    target = _target(request, doc)
    for operation in chosen:
        op_id = operation["id"]
        state_of = compared[op_id]
        if state_of.requests:
            out.existing += 1
            continue
        if len(out.requests_created) >= MAX_CREATED:
            out.remaining += 1
            continue
        if not state_of.action:  # cannot happen: step 1 added it
            out.failed.append(NotAdded(operation=op_id, reason="the connection holds no action for it"))
            continue
        draft = _request_draft(name, target, state_of.action, operation)
        result = validate_scenario(draft)
        if not result.valid:
            issues = "; ".join(str(i.message) for i in result.issues[:3])
            out.failed.append(NotAdded(operation=op_id, reason=issues))
            continue
        try:
            saved = await state.store.create(
                draft, comment=f"request added from the contract of '{name}'",
                project_id=body.project_id,
            )
        except ProjectNotFound as exc:
            raise HTTPException(404, f"project '{exc.args[0]}' not found")
        except Exception as exc:  # noqa: BLE001 - reported per operation, the rest go on
            log.warning("contract_request_not_saved", connection=name, operation=op_id,
                        error=str(exc))
            out.failed.append(NotAdded(operation=op_id, reason=f"not saved: {type(exc).__name__}"))
            continue
        out.requests_created.append(CreatedRequest(id=saved.id, name=saved.name, operation=op_id))
    return out
