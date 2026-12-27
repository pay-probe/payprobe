"""The API of the security module: ``/security/*`` (ADR-0021 phase 1).

Phase 1 is the safety layer. It holds authorisation records, the class of an
environment, the start and the stop of a security run, and the audit. No
attack exists yet: a security run executes saved scenarios inside the fence.

Who may do what (Decision 6):

===============================  ====================================  =========
Act                              Role                                  A person?
===============================  ====================================  =========
read records, runs, audit        any authenticated caller              no
create a record, start a run     ``admin``, ``operator``               yes
approve a record, resume         ``security``                          yes
revoke a record, stop one run    ``admin``, ``operator``, ``security`` yes
stop all                         any role                              yes
set the class of an environment  ``admin``                             yes
===============================  ====================================  =========

"A person" means: not the static bearer, not a service token, not an
agent's on-behalf-of token. No model starts traffic or decides here.

One stop is open to every caller: ``POST /runs/{id}/cancel`` of the run API
also stops a security run. Stopping is the safe direction, so it is not
refused; it is audited with the caller (:func:`cancelled`).

The orchestrator's ``main`` module binds its run machinery with
:func:`bind`. This module imports nothing from ``main``.
"""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from payprobe_common import security_scope as sc
from payprobe_common.redact import redact_text

from .. import auth as _auth
from report_service.gates import security_gate

from . import module_enabled, resolve
from .checks import CHECKS, SEVERITY_ORDER, derive_findings
from .resolve import Refusal
from .store import SecurityStore, StoreError, now_iso

log = logging.getLogger("payprobe.security")

RECORD_ROLES = ("admin", "operator")
APPROVE_ROLES = ("security",)
CLASS_ROLES = ("admin",)
ANY_ROLE: tuple[str, ...] = ()


def default_db() -> str:
    """Where the module keeps its records, runs and audit. An explicit
    ``SECURITY_DB`` wins. Otherwise a dev ``PAYPROBE_ENV`` keeps them in
    memory and anything else uses a file, the same rule as ``RUN_DB``."""
    explicit = os.environ.get("SECURITY_DB")
    if explicit:
        return explicit
    return ":memory:" if _auth._is_dev() else "/data/security.db"


_store: SecurityStore | None = None


def store() -> SecurityStore:
    global _store
    if _store is None:
        path = default_db()
        try:
            _store = SecurityStore(path)
        except Exception as exc:
            raise RuntimeError(
                f"the security module cannot open its store at {path} ({exc}). Set "
                "SECURITY_DB to a file in a folder this process can write"
            ) from exc
        if module_enabled() and not _store.persistent:
            log.warning(
                "PAYPROBE_SECURITY_MODULE is on and SECURITY_DB is in memory: authorisation "
                "records, the stop state and the audit are lost when this process stops. "
                "Set SECURITY_DB to a file on a volume."
            )
    return _store


def reset_store(path: str | None = None) -> SecurityStore:
    """Open the store again (tests, and a changed ``SECURITY_DB``)."""
    global _store
    _store = SecurityStore(path if path is not None else default_db())
    return _store


@dataclass
class Platform:
    """What the module needs from the orchestrator's run machinery."""

    scenario_api: str
    #: ``async (url) -> json``: the orchestrator's authenticated registry read
    get_json: Callable[[str], Awaitable[Any]]
    #: ``async (env_doc, env_name, scenario_ids, label) -> (env, scenarios, label)``
    resolve_run: Callable[..., Awaitable[tuple[dict, list[dict], str]]]
    #: ``async (run_id, env, scenarios, label) -> status``
    launch: Callable[..., Awaitable[str]]
    #: ``async (run_id, message) -> None``: trip the run's scope and cancel it
    stop_run: Callable[[str, str], Awaitable[None]]


_platform: Platform | None = None


def bind(platform: Platform) -> None:
    global _platform
    _platform = platform


def _p() -> Platform:
    if _platform is None:  # pragma: no cover - a wiring fault
        raise HTTPException(500, "the security module is not bound to the orchestrator")
    return _platform


# -- who is calling -----------------------------------------------------------


def untrusted_reason(claims: dict | None) -> str | None:
    """Why identities on this installation prove nothing, or None
    (Decision 6). In that state only loopback targets may be attacked, a
    person may approve their own record, and every audit row says so."""
    if (claims or {}).get("dev"):
        return "no authentication is configured"
    if _auth._is_dev():
        return "PAYPROBE_ENV is a dev value"
    if os.environ.get("AUTH_JWT_SECRET") == _auth.INSECURE_DEFAULT_SECRET:
        return "AUTH_JWT_SECRET is the compose placeholder"
    return None


def person(request: Request, roles: tuple[str, ...]) -> tuple[dict, str | None]:
    """The claims of a person who holds one of ``roles``, and the reason
    their identity is untrusted, if it is.

    A service credential and an agent's token are refused on every
    installation. A token without ``sub`` is refused: two such callers
    would compare equal. With no authentication configured there are no
    roles to check; the loopback rule is then the only fence."""
    claims = dict(getattr(request.state, "auth", None) or {})
    if claims.get("static") or claims.get("svc") or claims.get("act"):
        raise HTTPException(
            403,
            "this is a person's act: a user token is required, not a service "
            "credential and not an agent's token",
        )
    reason = untrusted_reason(claims)
    if claims.get("dev"):
        return claims, reason
    if not str(claims.get("sub") or "").strip():
        raise HTTPException(403, "the token names no user (no 'sub' claim)")
    if roles and not set(claims.get("roles") or []) & set(roles):
        raise HTTPException(403, f"requires one of roles: {', '.join(sorted(roles))}")
    return claims, reason


def _require_module() -> None:
    if not module_enabled():
        raise HTTPException(404, "Not Found")


router = APIRouter(prefix="/security", dependencies=[Depends(_require_module)])


def _refuse(exc: Exception) -> HTTPException:
    if isinstance(exc, Refusal):
        return HTTPException(exc.status, exc.message)
    if isinstance(exc, StoreError):
        return HTTPException(exc.status, str(exc))
    raise exc


# -- the registry -------------------------------------------------------------


async def registry_environment(name: str) -> dict:
    """The environment as the registry holds it. A bundled file and an
    inline document are never used here: they have no identity and no class."""
    import httpx

    p = _p()
    try:
        doc = await p.get_json(f"{p.scenario_api}/environments/{quote(name, safe='')}")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise Refusal(
                403,
                f"environment '{name}' is not a record of the registry. A bundled or "
                "inline environment has no class and is never a target",
            ) from exc
        raise Refusal(502, f"the registry answered HTTP {exc.response.status_code} for "
                           f"environment '{name}'. Nothing was started") from exc
    except Exception as exc:  # noqa: BLE001 - no registry, no run
        raise Refusal(502, f"the registry cannot be read ({type(exc).__name__}). "
                           "Nothing was started") from exc
    if not isinstance(doc, dict) or not doc.get("registry_uid"):
        raise Refusal(
            502,
            f"the registry returned environment '{name}' without an identity. Upgrade "
            "scenario-service: the security module needs it",
        )
    return doc


def class_of(name: str, registry_uid: str | None) -> dict:
    """The class of an environment: ``test``, ``production`` or None. A
    class recorded for an earlier registry record of the same name does not
    count: the record was deleted and made again since."""
    row = store().environment_class(name)
    if row is None or not row.get("classification"):
        return {"classification": None, "by": None, "at": None, "stale": False}
    if not registry_uid or row.get("registry_uid") != registry_uid:
        return {"classification": None, "by": row["by"], "at": row["at"], "stale": True}
    return {"classification": row["classification"], "by": row["by"], "at": row["at"],
            "stale": False}


def require_test_class(name: str, env_doc: dict) -> None:
    cls = class_of(name, env_doc.get("registry_uid"))
    if cls["classification"] == "production":
        raise Refusal(
            403,
            f"environment '{name}' is classified production. A production environment "
            "is never attacked, and no setting changes that",
        )
    if cls["classification"] != "test":
        why = (
            "it was deleted and created again after it was classified"
            if cls["stale"] else "it has no class"
        )
        raise Refusal(
            403,
            f"environment '{name}' is unclassified ({why}). An admin has to classify it "
            "as test on the Environments page first",
        )


async def _bin_ranges() -> dict[str, dict]:
    p = _p()
    try:
        ranges = await p.get_json(f"{p.scenario_api}/test-data/bin-ranges")
    except Exception as exc:  # noqa: BLE001
        raise Refusal(502, f"the test BIN ranges cannot be read ({type(exc).__name__})") from exc
    return {r["name"]: r for r in ranges or [] if isinstance(r, dict) and r.get("name")}


# -- state and overview -------------------------------------------------------


def _record_state(record: dict) -> str:
    """``draft``, ``approved``, ``expired``, ``not_yet_valid`` or ``revoked``."""
    if record["status"] != "approved":
        return record["status"]
    problem = resolve.window_problem(record)
    if problem is None:
        return "approved"
    return "expired" if "expired" in problem else "not_yet_valid"


def _shown(record: dict) -> dict:
    return {**record, "state": _record_state(record)}


@router.get("/state")
async def security_state(request: Request) -> dict:
    """What the page needs before it draws anything."""
    claims = getattr(request.state, "auth", None) or {}
    return {
        "enabled": True,
        "stopped": store().stopped(),
        "untrusted": untrusted_reason(claims),
        "persistent": store().persistent,
        "scope_key_shared": sc.key_is_shared(),
        "ceilings": {"max_rps": sc.MAX_RPS, "max_requests": sc.MAX_REQUESTS,
                     "max_duration_s": sc.MAX_DURATION_S, "record_max_days": sc.RECORD_MAX_DAYS},
        "techniques": list(sc.TECHNIQUES),
        "schemes": list(sc.SCHEMES),
        "phase": 1,
    }


@router.get("/overview")
async def security_overview() -> dict:
    """Every environment of the registry with its class, its valid records
    and its last security run. Reads what the module holds. Scans nothing."""
    p = _p()
    registry_error = None
    try:
        envs = await p.get_json(f"{p.scenario_api}/environments")
    except Exception as exc:  # noqa: BLE001 - the page still shows records and runs
        envs, registry_error = [], f"the registry cannot be read ({type(exc).__name__})"
    records = store().list_records()
    runs = store().list_runs()
    out = []
    for env in envs or []:
        key = env.get("key") or env.get("name")
        if not key:
            continue
        mine = [r for r in records if r.get("environment") == key]
        last = next((r for r in runs if r["environment"] == key), None)
        env_findings = store().list_findings(environment=key)
        out.append({
            "name": key,
            "label": env.get("name") or key,
            "description": env.get("description") or "",
            **class_of(key, env.get("registry_uid")),
            "records": {
                "valid": sum(1 for r in mine if _record_state(r) == "approved"),
                "draft": sum(1 for r in mine if r["status"] == "draft"),
            },
            "findings": _finding_counts(env_findings),
            "last_run": last and {k: last[k] for k in ("id", "status", "started_at",
                                                         "started_by", "stop_reason")},
        })
    return {
        "environments": sorted(out, key=lambda e: e["name"]),
        "registry_error": registry_error,
        "stopped": store().stopped(),
        "running": len(store().running_runs()),
    }


# -- the class of an environment ----------------------------------------------


class ClassBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    classification: str | None = None
    reason: str = ""


@router.get("/environments/{name}/classification")
async def get_classification(name: str) -> dict:
    try:
        env = await registry_environment(name)
    except Refusal as exc:
        raise _refuse(exc) from exc
    return {"name": name, **class_of(name, env.get("registry_uid"))}


@router.put("/environments/{name}/classification")
async def set_classification(name: str, body: ClassBody, request: Request) -> dict:
    """Say that an environment is ``test`` or ``production``, or take the
    class away (``null``). The class is bound to the registry record that
    exists now: delete the environment and make it again, and it is
    unclassified."""
    claims, untrusted = person(request, CLASS_ROLES)
    try:
        env = await registry_environment(name)
        store().set_environment_class(
            name, body.classification, env["registry_uid"], claims,
            # an audit row is never deleted: no card number may get into one
            untrusted=untrusted, reason=redact_text(body.reason.strip()[:500]),
        )
    except (Refusal, StoreError) as exc:
        raise _refuse(exc) from exc
    return {"name": name, **class_of(name, env["registry_uid"])}


# -- records ------------------------------------------------------------------


@router.get("/records")
async def list_records() -> list[dict]:
    return [_shown(r) for r in store().list_records()]


@router.get("/records/{rid}")
async def get_record(rid: str) -> dict:
    record = store().get_record(rid)
    if record is None:
        raise HTTPException(404, f"no authorisation record '{rid}'")
    return {**_shown(record), "hash_ok": store().record_hash_ok(record)
            if record["status"] != "draft" else None}


@router.post("/records", status_code=201)
async def create_record(doc: dict[str, Any], request: Request) -> dict:
    """Create a draft. The named BIN ranges are copied in by value, so the
    approver reads what will be signed."""
    claims, untrusted = person(request, RECORD_ROLES)
    try:
        clean = resolve.clean_record(doc, await _bin_ranges())
        return _shown(store().create_record(clean, claims, untrusted=untrusted))
    except (Refusal, StoreError) as exc:
        raise _refuse(exc) from exc


@router.post("/records/{rid}/approve")
async def approve_record(rid: str, request: Request) -> dict:
    """Approve a draft. The approver is a second person (the creator may
    approve only where identities are untrusted, and then only loopback
    targets). The record is frozen with the addresses of its targets."""
    claims, untrusted = person(request, APPROVE_ROLES)
    record = store().get_record(rid)
    if record is None:
        raise HTTPException(404, f"no authorisation record '{rid}'")
    if record["status"] != "draft":
        raise HTTPException(409, f"record '{rid}' is {record['status']}, not a draft")
    if not untrusted and record.get("created_by") == claims.get("sub"):
        raise HTTPException(
            403, "the person who created a record cannot approve it. Ask a second "
                 "person with the security role")
    try:
        problem = resolve.window_problem(record, approving=True)
        if problem:
            raise Refusal(400, problem)
        env = await registry_environment(record["environment"])
        require_test_class(record["environment"], env)
        targets, unresolved = await resolve.freeze_targets(record["targets"])
        if untrusted:
            outside = resolve.not_loopback(targets)
            if outside:
                raise Refusal(
                    403,
                    f"{', '.join(outside)} is not a loopback address. Identities on this "
                    f"installation are not trusted ({untrusted}), so a record may name "
                    "loopback targets only. Leave dev mode to approve another host",
                )
        frozen = {
            **{k: v for k, v in record.items()
               if k not in ("status", "content_hash", "revoked_by", "revoked_at", "state")},
            "targets": targets,
            "environment_uid": env["registry_uid"],
            "untrusted": bool(untrusted),
        }
        detail = {"providers_unresolved": unresolved} if unresolved else None
        return _shown(store().approve_record(rid, frozen, claims, detail, untrusted=untrusted))
    except (Refusal, StoreError) as exc:
        raise _refuse(exc) from exc


@router.post("/records/{rid}/revoke")
async def revoke_record(rid: str, request: Request) -> dict:
    """Revoke a draft or an approved record. Final. Runs that use the record
    are stopped."""
    claims, untrusted = person(request, RECORD_ROLES + APPROVE_ROLES)
    try:
        record = store().revoke_record(rid, claims, untrusted=untrusted)
    except StoreError as exc:
        raise _refuse(exc) from exc
    for run in store().running_runs():
        if run["record_id"] == rid:
            store().stop_run(run["id"], claims, reason="record_revoked", untrusted=untrusted)
            await _p().stop_run(run["id"], "the authorisation record was revoked")
    return _shown(record)


# -- runs ---------------------------------------------------------------------


class StartRun(BaseModel):
    """A security run names a record and saved scenarios, by id. It takes no
    inline environment, no inline scenario, no data rows, no fixtures and no
    debug session: what runs is what the registry holds."""

    model_config = ConfigDict(extra="forbid")
    record_id: str
    scenario_ids: list[str]
    label: str | None = None


def usable_record(rid: str, claims: dict, untrusted: str | None) -> dict:
    """The record a run may start under, or the 403 of Decision 2."""
    record = store().get_record(rid)
    if record is None:
        raise Refusal(403, f"no authorisation record '{rid}'. Nothing was started")
    if record["status"] != "approved":
        raise Refusal(403, f"authorisation record '{record['name']}' is {record['status']}. "
                           "Nothing was started")
    if not store().record_hash_ok(record):
        raise Refusal(403, f"authorisation record '{record['name']}' does not match its "
                           "hash: it was changed after approval. Nothing was started")
    problem = resolve.window_problem(record)
    if problem:
        raise Refusal(403, f"{problem}. Nothing was started")
    if not untrusted and record.get("approved_by") == claims.get("sub"):
        raise Refusal(403, "the person who approved a record cannot start a run under it")
    if record.get("untrusted") and not untrusted:
        # approved while identities proved nothing: it still names loopback
        # targets only, and the scope keeps saying so
        log.info("security record %s was approved in dev mode: loopback only", rid)
    return record


@router.get("/runs")
async def list_runs() -> list[dict]:
    return store().list_runs()


@router.get("/runs/{run_id}")
async def get_run(run_id: str) -> dict:
    run = store().get_run(run_id)
    if run is None:
        raise HTTPException(404, f"no security run '{run_id}'")
    return run


@router.post("/runs", status_code=201)
async def start_run(body: StartRun, request: Request) -> dict:
    """Start a security run under an approved record. Every refusal happens
    before anything connects, and says why."""
    claims, untrusted = person(request, RECORD_ROLES)
    p = _p()
    ids = [s for s in dict.fromkeys(body.scenario_ids) if s]
    if not ids:
        raise HTTPException(400, "a security run needs at least one scenario id")
    try:
        record = usable_record(body.record_id, claims, untrusted)
        latch = store().stopped()
        if latch:
            raise Refusal(409, f"security runs were stopped by {latch['by']} at {latch['at']}. "
                               "A security role holder has to resume them first")
        name = record["environment"]
        env_doc = await registry_environment(name)
        if env_doc.get("registry_uid") != record.get("environment_uid"):
            raise Refusal(
                403,
                f"environment '{name}' was deleted and created again after the record was "
                "approved. Create and approve a new record",
            )
        require_test_class(name, env_doc)
        try:
            # a run whose connections could not be read would fall back to the
            # environment's own adapters: refuse instead of guessing
            await p.get_json(f"{p.scenario_api}/connections")
        except Exception as exc:  # noqa: BLE001
            raise Refusal(502, f"the connections cannot be read ({type(exc).__name__}). "
                               "Nothing was started") from exc
        env_doc = {k: v for k, v in env_doc.items() if k not in ("key", "registry_uid")}
        env, scenarios, label = await p.resolve_run(env_doc, name, ids, body.label)
        label = redact_text(str(label))[:200]  # it is kept in the audit
        if not scenarios:
            raise Refusal(400, "no scenarios to run")
        resolve.step_problems(scenarios, record.get("techniques") or [])
        endpoints = resolve.run_endpoints(env, scenarios)
        if not endpoints:
            raise Refusal(400, "these scenarios connect to nothing")
        used = resolve.match_targets(endpoints, record)
        loopback_only = bool(untrusted or record.get("untrusted"))
        await resolve.addresses_now(used, loopback_only)

        run_id = str(uuid.uuid4())
        scope = sc.sign_scope(
            resolve.scope_document(run_id, record, str(claims.get("sub") or ""), loopback_only))
        env[sc.ENV_KEY] = scope
        store().add_run(
            run_id, "scenarios", record, claims,
            scope_hash=sc.content_hash(scope),
            detail={"scenario_ids": ids, "label": label,
                    "endpoints": sorted({ep.label() for ep in endpoints})},
            untrusted=untrusted,
        )
    except (Refusal, StoreError) as exc:
        raise _refuse(exc) from exc
    try:
        status = await p.launch(run_id, env, scenarios, f"security: {label}")
    except Exception as exc:
        store().finish_run(run_id, "error", f"{type(exc).__name__}: could not start")
        raise
    return {"run_id": run_id, "status": status, "record_id": record["id"]}


@router.post("/runs/{run_id}/stop")
async def stop_run(run_id: str, request: Request) -> dict:
    claims, untrusted = person(request, RECORD_ROLES + APPROVE_ROLES)
    try:
        run = store().stop_run(run_id, claims, untrusted=untrusted)
    except StoreError as exc:
        raise _refuse(exc) from exc
    await _p().stop_run(run_id, f"stopped by {claims.get('sub')}")
    return run


def cancelled(run_id: str, claims: dict | None) -> None:
    """A security run was stopped through the run API's cancel route. Any
    caller may do that, a service too: the audit row names it."""
    try:
        store().stop_run(run_id, claims or {"sub": "unknown"}, reason="cancelled")
    except Exception as exc:  # noqa: BLE001 - the stop itself must still happen
        log.error("security run %s: could not record its cancel: %s", run_id, exc)


def run_ended(run_id: str, status: str, summary: dict | None) -> None:
    """The orchestrator calls this when a security run's task ends."""
    stopped = ((summary or {}).get("security") or {}).get("stopped")
    try:
        if stopped:
            store().finish_run(run_id, "stopped", str(stopped.get("reason") or "stopped"))
        elif status == "cancelled":
            # cancelled by something that left no row of its own (another
            # replica, a shutdown): still a stop, and still audited
            store().finish_run(run_id, "stopped", "cancelled")
        else:
            store().finish_run(run_id, status)
    except Exception as exc:  # noqa: BLE001 - the run itself is over either way
        log.error("security run %s: could not record its end: %s", run_id, exc)
    # Derive findings from whatever the run decided, even when it was stopped:
    # a case that never ran carries no verdict, so only the cases that finished
    # open, reopen or resolve a finding (ADR-0021 phase 2).
    try:
        run = store().get_run(run_id)
        if run is not None:
            tally = derive_findings(
                store(), run_id, str(run.get("environment") or ""),
                str(run.get("record_id") or ""), summary,
            )
            if any(tally.values()):
                log.info("security run %s findings: %s", run_id, tally)
    except Exception as exc:  # noqa: BLE001 - bookkeeping over a finished run
        log.error("security run %s: could not derive findings: %s", run_id, exc)


def may_run(run_id: str) -> str | None:
    """Why a security run that is about to execute must not, or None. Read
    again in the task itself: a stop-all can land between the start request
    and the first step."""
    if store().stopped():
        return "security runs were stopped before this run began"
    run = store().get_run(run_id)
    if run is None or run["status"] != "running":
        return "this security run was stopped before it began"
    return None


# -- stop all, resume ---------------------------------------------------------


@router.post("/stop-all")
async def stop_all(request: Request) -> dict:
    """Stop every security run, and refuse new ones until someone with the
    security role resumes. Any signed-in person may press this."""
    claims, untrusted = person(request, ANY_ROLE)
    running = store().stop_all(claims, untrusted=untrusted)
    for run in running:
        await _p().stop_run(run["id"], f"stop-all by {claims.get('sub')}")
    return {"stopped": [r["id"] for r in running], "state": store().stopped()}


@router.post("/resume")
async def resume(request: Request) -> dict:
    claims, untrusted = person(request, APPROVE_ROLES)
    try:
        store().resume(claims, untrusted=untrusted)
    except StoreError as exc:
        raise _refuse(exc) from exc
    return {"state": store().stopped()}


# -- audit --------------------------------------------------------------------


@router.get("/audit")
async def audit(limit: int = 100, before: int | None = None) -> dict:
    rows = store().audit_rows(limit=limit, before=before)
    return {"rows": rows, "next_before": rows[-1]["seq"] if rows and rows[-1]["seq"] > 1 else None}


@router.get("/audit/verify")
async def audit_verify() -> dict:
    return store().verify()


# -- findings -----------------------------------------------------------------


def _finding_counts(findings: list[dict]) -> dict:
    """A small tally of a set of findings for a page or a badge."""
    out = {"open": 0, "fixed": 0, "accepted": 0, "critical": 0, "high": 0}
    for f in findings:
        out[f["status"]] = out.get(f["status"], 0) + 1
        if f["status"] == "open" and f["severity"] in ("critical", "high"):
            out[f["severity"]] += 1
    return out


def _order(findings: list[dict]) -> list[dict]:
    """Worst first: open before resolved, critical before low, newest last-seen
    first inside a tier."""
    status_rank = {"open": 0, "accepted": 1, "fixed": 2}
    return sorted(
        findings,
        key=lambda f: (status_rank.get(f["status"], 9),
                       SEVERITY_ORDER.get(f["severity"], 9),
                       f.get("last_seen") or ""),
    )


@router.get("/checks")
async def list_checks() -> dict:
    """The catalog: what each check looks for, its severity, its fix and the
    control it maps to. Static; reads nothing."""
    return {"checks": [
        {"id": c.id, "title": c.title, "severity": c.severity, "fix": c.fix,
         "control": c.control, "pci": list(c.pci), "built": c.built}
        for c in CHECKS.values()
    ]}


@router.get("/findings")
async def list_findings(
    environment: str | None = None, status: str | None = None,
    run_id: str | None = None,
) -> dict:
    """Findings, worst first, with the gate verdict over the open set. The
    gate also flags any finding whose content hash no longer matches."""
    findings = store().list_findings(environment=environment, status=status, run_id=run_id)
    gate = security_gate(store().list_findings(environment=environment), now=now_iso())
    return {"findings": _order(findings), "counts": _finding_counts(findings), "gate": gate}


@router.get("/findings/{fid}")
async def get_finding(fid: str) -> dict:
    found = store().get_finding(fid)
    if found is None:
        raise HTTPException(404, f"no finding '{fid}'")
    return {**found, "hash_ok": store().finding_hash_ok(found)}


class AcceptBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = ""
    until: str = ""


@router.post("/findings/{fid}/accept")
async def accept_finding(fid: str, body: AcceptBody, request: Request) -> dict:
    """A security-role holder accepts the risk of an open finding for a bounded
    window. The gate then treats it as not blocking until ``until`` passes."""
    claims, untrusted = person(request, APPROVE_ROLES)
    reason = (body.reason or "").strip()
    until = (body.until or "").strip()
    if not reason:
        raise HTTPException(400, "an acceptance needs a reason")
    if not until:
        raise HTTPException(400, "an acceptance needs an 'until' date (ISO 8601)")
    try:
        return store().accept_finding(fid, claims, reason, until, untrusted=untrusted)
    except StoreError as exc:
        raise _refuse(exc) from exc
