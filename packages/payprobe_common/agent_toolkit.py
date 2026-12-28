"""The general assistant's tool layer — registry, guardrails, journal — ONCE.

Both assistant frontends drive the same declarative tool surface:

* **scenario-service** (in-process ``/agent/chat``) plugs in a *stores* backend
  that touches ``app.state`` directly;
* the standalone **payprobe-assistant** service plugs in a *REST* backend that
  calls the PayProbe services over HTTP.

Historically each service carried its own copy of this file and they drifted
(the environments and networks tools each had to be added twice). This module
is the single source of truth: tool names, tiers, JSON schemas, guardrails,
response shapes and the reversible change journal live here; a backend only
implements the ~30 primitive resource operations in :class:`Backend`.

Design notes
------------
* **Tiers.** ``read`` tools never mutate; ``write`` tools do and are journalled.
  ``execute`` tools (ADR-0007) fire ad-hoc traffic at live targets — they are
  NOT journalled because there is nothing to restore (traffic, not config; the
  reversibility invariant applies to configuration writes). A caller can expose
  only the ``read`` tier (advisor mode) via :func:`tools_for`.
* **Guardrails live here, not in the prompt.** The model proposes; this layer is
  the bouncer. Builtins can't be destroyed and a connection a scenario still
  reaches can't be deleted: enforced regardless of what the model asks. What
  "reaches" means is the run's own rule, read from the registry's index
  through one backend op (``connection_usage``, ADR-0022), for every caller.
* **Every write is reversible — from data, not closures.** Each write records
  the *prior state* (``before``) of what it touched. Restoring is a pure
  function of (resource, key, before), so the journal is JSON-serializable,
  persistable (Redis) and replayable by any replica — see :func:`restore_journal`.
"""
from __future__ import annotations

import math as _math
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from .connection_resolution import UNKNOWN_SERVICE_PHRASE
from .crypto import fingerprint, is_secret_key, mask_fingerprint, secret_index, unmask_doc


class GuardrailError(Exception):
    """A write the safety layer refuses regardless of the model's intent."""


class ToolError(Exception):
    """A tool failed for an ordinary reason (not found, invalid args, …)."""


def _without(d: dict, *drop: str) -> dict:
    return {k: v for k, v in (d or {}).items() if k not in drop}


# -- backend interface ---------------------------------------------------------

class Backend(Protocol):
    """The primitive resource operations a deployment supplies.

    Conventions every implementation follows:

    * ``get_*`` returns a plain dict, or ``None`` when the resource doesn't
      exist (backends map their native not-found — a store ``None`` or an
      HTTP 404 — to ``None``).
    * ``put_*``/``create_*`` raise :class:`ToolError` for invalid documents.
    * ``delete_starter_flow`` raises :class:`GuardrailError` for builtins.
    * ``validate_*`` returns ``{"valid": bool, "issues": [...]}`` where an
      issue is a dict with ``severity``/``message`` (or a bare string).
    * All values are JSON-able dicts/lists — never model instances.
    * Connections and environments come back with their secrets **masked**
      (ADR-0021). ``get_connection_material`` is the one exception: it returns
      the clear document and is called only to capture a journal `before`,
      which restore must be able to write back.
    """

    # connections
    def list_connections(self) -> list[dict]: ...
    def get_connection(self, name: str) -> dict | None: ...
    def get_connection_material(self, name: str) -> dict | None: ...
    def put_connection(self, name: str, config: dict) -> dict: ...
    def delete_connection(self, name: str) -> None: ...
    # which scenarios reach a connection by the run's rule (a pick, a group
    # it is a member of, the default of a step's type), from the registry's
    # index: ``{"connection", "scenarios": [{"id", "name", "how"}], "total"}``,
    # or None for an unknown connection. The delete guard reads it.
    def connection_usage(self, name: str) -> dict | None: ...
    # service registry (ADR-0022; read-only surface, no write tool exists)
    def list_services(self, filters: dict | None = None) -> dict: ...
    def get_service(self, name: str) -> dict | None: ...
    # the status board lives with run history, in the orchestrator
    def list_service_status(self, service: str | None = None) -> list[dict]: ...
    # environments (read-only surface)
    def list_environments(self) -> list[dict]: ...
    def get_environment(self, name: str) -> dict | None: ...
    # catalog / formats
    def list_catalog(self) -> list[dict]: ...
    def list_formats(self, protocol: str | None = None) -> list[dict]: ...
    def get_format(self, fid: str) -> dict | None: ...
    # tables
    def list_tables(self) -> list[dict]: ...
    def get_table(self, name: str) -> dict | None: ...
    def put_table(self, name: str, draft: dict) -> dict: ...
    def delete_table(self, name: str) -> None: ...
    # global variables
    def get_global_variables(self) -> dict: ...
    def set_global_variables(self, variables: dict, secrets: list) -> dict: ...
    # starter flows
    def list_starter_flows(self) -> list[dict]: ...
    def get_starter_flow(self, fid: str) -> dict | None: ...
    def create_starter_flow(self, draft: dict, fid: str | None = None) -> dict: ...
    def delete_starter_flow(self, fid: str) -> None: ...
    # scenarios
    def list_scenarios(self, project_id: str | None = None) -> list[dict]: ...
    def get_scenario(self, sid: str) -> dict | None: ...
    def create_scenario(self, draft: dict, project_id: str | None,
                        comment: str) -> dict: ...
    def update_scenario(self, sid: str, draft: dict, comment: str) -> dict: ...
    def delete_scenario(self, sid: str) -> None: ...
    def validate_scenario(self, draft: dict) -> dict: ...
    # networks (network flows, ADR-0004)
    def list_networks(self) -> list[dict]: ...
    def get_network(self, nid: str) -> dict | None: ...
    def put_network(self, nid: str, draft: dict) -> dict: ...
    def delete_network(self, nid: str) -> None: ...
    def validate_network(self, draft: dict) -> dict: ...
    def plan_network(self, nid: str) -> dict | None: ...
    # runtime visibility (orchestrator; read-only — the assistant never
    # starts/stops anything, that stays with the operator)
    def platform_status(self) -> dict: ...
    def list_runs(self) -> list[dict]: ...
    # deterministic per-scenario history of one run (ADR-0010): the evidence
    # an agent's "regression" claim is checked against; None for an unknown run
    def get_run_regression(self, run_id: str) -> dict | None: ...
    def list_network_runs(self) -> list[dict]: ...
    def list_running_participants(self) -> list[dict]: ...
    def list_running_simulators(self) -> list[dict]: ...
    def list_load_runs(self) -> list[dict]: ...
    def get_load_run(self, run_id: str) -> dict | None: ...
    # load runs are the one runtime START the assistant may perform: ad-hoc
    # traffic (like the playground), not a config mutation — so `execute` tier,
    # unjournalled. The operator stops it (or it drains on duration).
    def start_load_run(self, spec: dict) -> dict: ...
    # model insights (insight-service, ADR-0005; read-only + advisory —
    # get_* maps a 404 to None like every other resource)
    def get_run_insights(self, run_id: str) -> dict | None: ...
    def list_insight_predictions(
        self, environment: str | None = None) -> dict: ...
    # ADR-0010: the insight service as a first-class agent tool — its status,
    # one scenario's prediction, the learned taxonomy, and (execute tier) a
    # training pass that writes only to the insight service's own model store
    def insight_status(self) -> dict: ...
    def get_scenario_prediction(
        self, scenario_id: str, environment: str | None = None) -> dict | None: ...
    def list_insight_categories(self) -> Any: ...
    def train_insights(self) -> dict: ...
    # deterministic run history from the orchestrator (ADR-0010): per-day
    # trend and per-scenario flakiness, the evidence an observer cites
    def run_trend(self, days: int = 30, label: str | None = None) -> list[dict]: ...
    def run_flakiness(self, days: int = 30, label: str | None = None,
                      min_runs: int = 3) -> list[dict]: ...
    # playground (orchestrator, ADR-0007): ad-hoc execution BY REFERENCE —
    # the orchestrator resolves the target server-side (connection ⊕ override
    # matrix; secrets never round-trip) and echoes masked payloads.
    def playground_targets(self) -> dict: ...
    def playground_execute(self, target: dict, action: str, payload: dict,
                           message_format_id: str | None = None,
                           label: str | None = None) -> dict: ...


# -- change journal (serializable; restore is derived from `before`) ----------

@dataclass
class ChangeRecord:
    seq: int
    tool: str
    resource: str          # "connection", "table", "scenario", "network_flow", …
    key: str               # the name/id touched
    summary: str           # human-readable ("created connection 'switch'")
    before: Any            # prior state (None if the resource didn't exist)
    after: Any = None      # state right after the write (None if deleted);
                           # display-only — restore derives from `before` alone

    def to_dict(self) -> dict:
        return {"seq": self.seq, "tool": self.tool, "resource": self.resource,
                "key": self.key, "summary": self.summary,
                "before": self.before, "after": self.after}


@dataclass
class ChangeJournal:
    """Records reversible writes for one assistant session, as plain data.

    ``on_record`` (optional) is called with each record's dict the moment it
    is made, which is *before* the write it protects executes: a caller that
    persists the record there (agent-hub does, per heartbeat) makes the
    ``before`` snapshot durable first, and if persisting fails the exception
    stops the write, so no change ever happens without a journal entry."""

    records: list[ChangeRecord] = field(default_factory=list)
    on_record: Callable[[dict], None] | None = None
    _seq: int = 0

    def record(self, tool: str, resource: str, key: str, summary: str,
               before: Any) -> ChangeRecord:
        self._seq += 1
        rec = ChangeRecord(self._seq, tool, resource, key, summary, before)
        if self.on_record is not None:
            self.on_record(rec.to_dict())  # durable before the write; a failure refuses it
        self.records.append(rec)
        return rec

    def entries(self) -> list[dict]:
        """Journal view for the UI (no ``before`` payload)."""
        return [{"seq": r.seq, "tool": r.tool, "resource": r.resource,
                 "key": r.key, "summary": r.summary} for r in self.records]

    def dump(self) -> list[dict]:
        """Full serializable records (incl. ``before``) for persistence."""
        return [r.to_dict() for r in self.records]

    def revert(self, ctx: "ToolContext") -> int:
        """Undo every recorded change, newest first. Returns the count."""
        n = restore_journal(ctx, self.dump())
        self.records.clear()
        return n


def _quiet(fn: Callable, *args: Any) -> None:
    try:
        fn(*args)
    except Exception:  # noqa: BLE001 — restore is best-effort per record
        pass


def restore_one(ctx: "ToolContext", rec: dict) -> None:
    """Restore a single record so the resource matches its ``before`` state.

    Pure function of the record: if ``before`` is None the resource didn't exist
    (so delete it); otherwise re-create/replace it with the prior value. Works
    for both create/update and delete records."""
    resource, key, before = rec["resource"], rec["key"], rec.get("before")
    b = ctx.backend

    if resource == "variables":  # global vars always exist; restore the snapshot
        b.set_global_variables(before.get("variables", {}),
                               before.get("secrets", []))
    elif resource == "connection":
        if before is None:
            _quiet(b.delete_connection, key)
        else:
            doc = _without(before, "name")
            try:
                b.put_connection(key, doc)
            except Exception as exc:  # noqa: BLE001 - only one cause is handled
                # ADR-0022: the service this connection named was deleted
                # after the journalled write. A refused restore would leave
                # the write standing (invariant: every write is reversible),
                # so the connection comes back without the membership.
                if not doc.get("service") or UNKNOWN_SERVICE_PHRASE not in str(exc):
                    raise
                b.put_connection(key, _without(doc, "service"))
    elif resource == "table":
        if before is None:
            _quiet(b.delete_table, key)
        else:
            b.put_table(key, _without(before, "name"))
    elif resource == "starter_flow":
        if before is None:
            _quiet(b.delete_starter_flow, key)
        else:
            b.create_starter_flow(
                _without(before, "id", "builtin", "updated_at"), fid=key)
    elif resource == "scenario":
        if before is None:                       # was created → delete it
            _quiet(b.delete_scenario, key)
        else:                                    # was updated → restore prior doc
            b.update_scenario(
                key,
                _without(before, "id", "version", "created_at", "updated_at",
                         "project_id"),
                "revert via assistant")
    elif resource == "network_flow":
        if before is None:
            _quiet(b.delete_network, key)
        else:
            b.put_network(key, _without(before, "id", "updated_at"))


def restore_journal(ctx: "ToolContext", records: list[dict]) -> int:
    """Replay ``records`` newest-first to undo them. Returns the count restored.
    Tolerant: a record that can't be restored is skipped, not fatal."""
    n = 0
    for rec in reversed(records):
        try:
            restore_one(ctx, rec)
            n += 1
        except Exception:  # noqa: BLE001 - one bad record shouldn't block the rest
            continue
    return n


# -- tool context ---------------------------------------------------------------

@dataclass
class ToolContext:
    """What the handlers act on: a :class:`Backend` plus per-session state.

    ``journal`` accumulates undoable writes."""

    backend: Any
    journal: ChangeJournal = field(default_factory=ChangeJournal)


# -- tool spec + registry ---------------------------------------------------------

@dataclass
class ToolSpec:
    name: str
    tier: str              # "read" | "write"
    description: str
    parameters: dict       # JSON schema (object)
    handler: Callable[[Any, dict], Any]


REGISTRY: dict[str, ToolSpec] = {}


def _tool(name: str, tier: str, description: str, parameters: dict):
    def deco(fn: Callable[[Any, dict], Any]) -> Callable:
        REGISTRY[name] = ToolSpec(name, tier, description, parameters, fn)
        return fn
    return deco


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props,
            "required": required or [], "additionalProperties": True}


_STR = {"type": "string"}


#: every tier: read (never mutates), write (journalled config change),
#: execute (fires ad-hoc traffic; not journalled — nothing to restore).
ALL_TIERS: tuple[str, ...] = ("read", "write", "execute")


def tools_for(tiers: tuple[str, ...] = ALL_TIERS) -> list[ToolSpec]:
    """The tools available for a set of tiers (e.g. ``("read",)`` = advisor)."""
    return [t for t in REGISTRY.values() if t.tier in tiers]


def schemas_for(tiers: tuple[str, ...] = ALL_TIERS) -> list[dict]:
    """Provider-agnostic tool schemas to hand a tool-calling model."""
    return [{"name": t.name, "description": t.description,
             "parameters": t.parameters} for t in tools_for(tiers)]


# How to read a resource's current state, for the display-only `after`
# snapshot on journal records. Restore NEVER uses `after` (invariant: restore
# is a pure function of `before`), so a missing getter only degrades the diff.
_AFTER_GETTERS: dict[str, Callable[["Backend", str], Any]] = {
    "connection": lambda b, k: b.get_connection(k),
    "table": lambda b, k: b.get_table(k),
    "starter_flow": lambda b, k: b.get_starter_flow(k),
    "scenario": lambda b, k: b.get_scenario(k),
    "network_flow": lambda b, k: b.get_network(k),
    "variables": lambda b, k: b.get_global_variables(),
}


def _capture_after(ctx: ToolContext, first_new: int) -> None:
    """Fill ``after`` on journal records appended by the write that just ran."""
    for rec in ctx.journal.records[first_new:]:
        getter = _AFTER_GETTERS.get(rec.resource)
        if getter is None:
            continue
        try:
            rec.after = getter(ctx.backend, rec.key)
        except Exception:  # noqa: BLE001 — display-only, never fail the write
            rec.after = None


def dispatch(ctx: ToolContext, name: str, args: dict | None = None,
             tiers: tuple[str, ...] | None = None) -> dict:
    """Execute one tool call. Always returns a JSON-able envelope; never raises
    for ordinary failures so the agent loop can feed the result back to the
    model and let it recover.

    ``tiers`` (when given) is enforced at EXECUTION time, not just at
    schema-visibility time — a tool outside the allowed tiers is refused even
    if the model somehow calls it (advisor mode defense-in-depth; plan mode
    shows write schemas but must never run them)."""
    args = args or {}
    spec = REGISTRY.get(name)
    if spec is None:
        return {"tool": name, "ok": False,
                "error": f"unknown tool '{name}'", "guardrail": False}
    if tiers is not None and spec.tier not in tiers:
        return {"tool": name, "ok": False, "guardrail": True,
                "error": f"tool '{name}' ({spec.tier}) is not executable in "
                         "this mode — describe the change in your plan "
                         "instead of performing it"}
    n_records = len(ctx.journal.records)
    try:
        result = spec.handler(ctx, args)
        if spec.tier == "write":
            _capture_after(ctx, n_records)
        # every caller of dispatch hands the result to a model or an API
        # viewer (both assistants do so without a scope), so secret-named
        # values are masked here, for every path (ADR-0021, invariant 8)
        return {"tool": name, "ok": True, "tier": spec.tier, "result": mask_secrets(result)}
    except GuardrailError as exc:
        return {"tool": name, "ok": False, "error": str(exc), "guardrail": True}
    except (ToolError, ValueError, KeyError, RuntimeError) as exc:
        return {"tool": name, "ok": False, "error": str(exc), "guardrail": False}
    except Exception as exc:  # noqa: BLE001 — any other failure is data for the model too
        # e.g. http.client.InvalidURL from an id a model invented: the loop
        # must see an error envelope and carry on, never lose the heartbeat.
        return {"tool": name, "ok": False, "guardrail": False,
                "error": f"{type(exc).__name__}: {exc}"}


def _issue_errors(check: dict) -> list[str]:
    """Error-severity messages from a ``validate_*`` result (dicts or strings)."""
    out: list[str] = []
    for i in check.get("issues", []):
        if isinstance(i, dict):
            if i.get("severity", "error") == "error":
                out.append(str(i.get("message", i)))
        else:
            out.append(str(i))
    return out


# =============================================================================
# READ tools
# =============================================================================

@_tool("list_connections", "read",
       "List saved adapter connections (named endpoints a scenario targets).",
       _obj({}))
def _list_connections(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.list_connections()


@_tool("get_connection", "read", "Get one connection by name.",
       _obj({"name": _STR}, ["name"]))
def _get_connection(ctx: ToolContext, args: dict) -> Any:
    conn = ctx.backend.get_connection(args["name"])
    if conn is None:
        raise ToolError(f"no connection '{args['name']}'")
    return conn


_SERVICE_FILTERS = ("owner", "tier", "lifecycle", "tag", "q")


@_tool("list_services", "read",
       "List the registered services: the systems under test (a switch, an "
       "issuer host, a fraud API). Each has owner, tier, lifecycle, tags and "
       "counts: `interfaces` (outbound connections PayProbe calls), "
       "`stand_ins` (inbound connections PayProbe listens on in its place), "
       "`scenarios` (scenarios that cover it), `requests` (how many of "
       "those are single requests), `operations` and `operations_covered` "
       "(the operations of the contracts uploaded for its connections, and "
       "how many of them a request or a step already calls) and `used_by`. "
       "Also returns "
       "`unassigned_connections`. Optional filters combine with AND; `q` "
       "matches words in name, title, description, owner and tags. A service "
       "holds no address: read its interfaces with get_service.",
       _obj({"owner": _STR, "tier": _STR, "lifecycle": _STR, "tag": _STR, "q": _STR}))
def _list_services(ctx: ToolContext, args: dict) -> Any:
    filters = {k: args[k] for k in _SERVICE_FILTERS if args.get(k)}
    return ctx.backend.list_services(filters)


@_tool("get_service", "read",
       "One registered service by name: its record, its `interfaces` (the "
       "connections that name it, with adapter type, role, display "
       "address and `contract`: the title, version and operation counts of "
       "the contract uploaded for it, or null), the `scenarios` that cover "
       "it (`via` is `direct` or `call`; "
       "`request: true` marks a scenario of one action step, with its "
       "`target`, `action` and number of `checks`: the requests of the "
       "service), what it depends on, what depends on it, and `status`: per "
       "environment, the verdict of the last finished run that covered it "
       "(passed, blocked, error or failed) with its run id and `build`, the "
       "build that run judged. `builds` on the record is the build declared "
       "per environment (version, source, set_by, set_at); a person or a "
       "deploy pipeline declares it. When `status` names another build than "
       "`builds`, the declared build is not tested yet. Coverage is a "
       "forecast from the registry; `status` is what runs recorded.",
       _obj({"name": _STR}, ["name"]))
def _get_service(ctx: ToolContext, args: dict) -> Any:
    name = args["name"]
    svc = ctx.backend.get_service(name)
    if svc is None:
        raise ToolError(f"no service '{name}'")
    try:
        svc["status"] = ctx.backend.list_service_status(name)
    except Exception as exc:  # noqa: BLE001 - the record is still an answer
        svc["status"] = None
        svc["status_note"] = f"the status board could not be read: {exc}"
    return svc


@_tool("list_environments", "read",
       "List run environments (adapter-target profiles a run executes "
       "against, e.g. 'mock'). These are NOT connections — an environment is "
       "the named target you pass as environment_name when running a scenario.",
       _obj({}))
def _list_environments(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.list_environments()


@_tool("get_environment", "read",
       "Get one run environment profile (its adapters + config) by name.",
       _obj({"name": _STR}, ["name"]))
def _get_environment(ctx: ToolContext, args: dict) -> Any:
    env = ctx.backend.get_environment(args["name"])
    if env is None:
        raise ToolError(f"no environment '{args['name']}'")
    return env


@_tool("list_catalog", "read",
       "List the step catalog: adapter targets with their actions/params.",
       _obj({}))
def _list_catalog(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.list_catalog()


@_tool("list_formats", "read",
       "List registered ISO 8583 / ISO 20022 message formats.",
       _obj({"protocol": _STR}))
def _list_formats(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.list_formats(args.get("protocol"))


@_tool("get_format", "read", "Get one message format by id.",
       _obj({"fid": _STR}, ["fid"]))
def _get_format(ctx: ToolContext, args: dict) -> Any:
    fmt = ctx.backend.get_format(args["fid"])
    if fmt is None:
        raise ToolError(f"no message format '{args['fid']}'")
    return fmt


@_tool("list_tables", "read", "List saved data tables.", _obj({}))
def _list_tables(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.list_tables()


@_tool("list_starter_flows", "read",
       "List saved starter flows (editor palette building blocks).", _obj({}))
def _list_starter_flows(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.list_starter_flows()


@_tool("get_global_variables", "read",
       "Get global variables (and which names are secret).", _obj({}))
def _get_global_variables(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.get_global_variables()


@_tool("list_scenarios", "read",
       "List saved scenarios (summaries). Optionally filter by project.",
       _obj({"project_id": _STR}))
def _list_scenarios(ctx: ToolContext, args: dict) -> Any:
    return [_scenario_summary(s) for s in ctx.backend.list_scenarios(args.get("project_id"))]


@_tool("get_scenario", "read", "Get a full scenario document by id.",
       _obj({"scenario_id": _STR}, ["scenario_id"]))
def _get_scenario(ctx: ToolContext, args: dict) -> Any:
    sc = ctx.backend.get_scenario(args["scenario_id"])
    if sc is None:
        raise ToolError(f"no scenario '{args['scenario_id']}'")
    return sc


@_tool("validate_scenario", "read",
       "Validate a scenario draft (structure + references) without saving. "
       "`scenario` is a ScenarioDraft (name, steps[{id,target,action,...}], …).",
       _obj({"scenario": {"type": "object"}}, ["scenario"]))
def _validate_scenario(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.validate_scenario(args.get("scenario") or {})


# -- networks (canvas-authored composites of the simulated network) ------------

def _network_summary(d: dict | None) -> dict:
    d = d or {}
    kinds: dict[str, int] = {}
    for n in d.get("nodes") or []:
        kinds[n.get("kind", "?")] = kinds.get(n.get("kind", "?"), 0) + 1
    return {"id": d.get("id"), "name": d.get("name"),
            "description": d.get("description", ""),
            "nodes": kinds, "edges": len(d.get("edges") or []),
            "updated_at": d.get("updated_at")}


@_tool("list_networks", "read",
       "List saved networks (network flows) — canvas-authored composites of "
       "the simulated payment network: participant flows × instances, "
       "simulators, participant groups and traffic-driver scenarios, wired "
       "with 'sends traffic to' edges. NOT participant flows themselves.",
       _obj({}))
def _list_networks(ctx: ToolContext, args: dict) -> Any:
    return [_network_summary(d) for d in ctx.backend.list_networks()]


@_tool("get_network", "read",
       "Get one network (network flow) by id: nodes, wiring edges, layout.",
       _obj({"network_id": _STR}, ["network_id"]))
def _get_network(ctx: ToolContext, args: dict) -> Any:
    net = ctx.backend.get_network(args["network_id"])
    if net is None:
        raise ToolError(f"no network '{args['network_id']}'")
    return net


@_tool("plan_network", "read",
       "The resolved launch plan of a network: participants in callees-first "
       "start order (topological sort of the wiring), plus simulators (started "
       "first) and initiators (fired last). Dry-run — nothing starts.",
       _obj({"network_id": _STR}, ["network_id"]))
def _plan_network(ctx: ToolContext, args: dict) -> Any:
    plan = ctx.backend.plan_network(args["network_id"])
    if plan is None:
        raise ToolError(f"no network '{args['network_id']}'")
    return plan


@_tool("validate_network", "read",
       "Validate a network draft (node configs, wiring direction, cycles, "
       "dangling flow/group references) without saving. `network` is a "
       "NetworkFlowDraft: {name, nodes:[{id, kind: participant|scenario|"
       "simulator|group, config}], edges:[{source,target}]}.",
       _obj({"network": {"type": "object"}}, ["network"]))
def _validate_network(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.validate_network(args.get("network") or {})


# -- runtime visibility (read-only over the orchestrator) ----------------------

@_tool("platform_status", "read",
       "Live platform status: which PayProbe services are up (scenario-service, "
       "orchestrator, Redis, auth, MCP, assistant, …) plus headline counts. THE "
       "tool for 'what is running / is the platform healthy' questions.",
       _obj({}))
def _platform_status(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.platform_status()


@_tool("list_runs", "read",
       "Recent scenario-run history (newest first): id, label, status, "
       "pass/fail verdict. Read-only — this does NOT start runs.",
       _obj({"limit": {"type": "integer"}}))
def _list_runs(ctx: ToolContext, args: dict) -> Any:
    rows = ctx.backend.list_runs()
    limit = int(args.get("limit") or 20)
    return rows[:limit]


@_tool("get_run_regression", "read",
       "Deterministic regression evidence for ONE run, from the platform's run "
       "history: per scenario, whether it passed in an earlier run "
       "(conclusion 'regression'), failed in every earlier run ('never_passed') "
       "or has no history ('first_run'), with the last passing run id and the "
       "current failure streak. THE authority on 'is this a regression': "
       "report its `verdict`, never your own guess.",
       _obj({"run_id": _STR}, ["run_id"]))
def _get_run_regression(ctx: ToolContext, args: dict) -> Any:
    ev = ctx.backend.get_run_regression(args["run_id"])
    if ev is None:
        raise ToolError(f"run '{args['run_id']}' not found")
    return ev


@_tool("list_network_runs", "read",
       "Live network runs (started networks / simulated payment networks): "
       "per-run readiness health (live/total/ready) and every instance's bound "
       "endpoint. THE tool for 'which networks are running right now'.",
       _obj({}))
def _list_network_runs(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.list_network_runs()


@_tool("list_running_participants", "read",
       "Running participant-flow listeners: bound endpoint, owner (standalone "
       "vs a network run), protocol, message count.",
       _obj({}))
def _list_running_participants(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.list_running_participants()


@_tool("list_running_simulators", "read",
       "Live simulators (payShield HSM, VISA, CyberSource, …): port, protocol, "
       "received count, chaos state.",
       _obj({}))
def _list_running_simulators(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.list_running_simulators()


@_tool("list_load_runs", "read",
       "Load/stress-run history (newest first) with headline metrics "
       "(tps / p95 / success rate / duration).",
       _obj({"limit": {"type": "integer"}}))
def _list_load_runs(ctx: ToolContext, args: dict) -> Any:
    rows = ctx.backend.list_load_runs()
    limit = int(args.get("limit") or 20)
    return rows[:limit]


@_tool("get_load_run", "read",
       "Live or persisted detail for ONE load run: achieved tps, "
       "sent/received/errors, latency percentiles (p50/p95/p99), saturation and "
       "worker count. Poll this after start_load_run until `status` is "
       "'completed' to report the final metrics.",
       _obj({"run_id": _STR}, ["run_id"]))
def _get_load_run(ctx: ToolContext, args: dict) -> Any:
    out = ctx.backend.get_load_run(args["run_id"])
    if out is None:
        raise ToolError(f"no load run '{args['run_id']}'")
    return out


# -- model insights (insight-service, ADR-0005 — advisory, read-only) ----------

@_tool("get_run_insights", "read",
       "ADVISORY model insights for one run's failures: each failed step "
       "categorized (heuristic taxonomy + learned clusters; `novel` marks "
       "shapes no rule anticipated) with an evidence-pack `explanation` — the "
       "failure's place in the scenario's history, prior identical-signature "
       "failures, whether the scenario later recovered, and a suggested fix. "
       "THE tool for 'why did this run fail?'. A model OPINION: use it to "
       "triage and explain, never as a verdict — gates stay deterministic.",
       _obj({"run_id": _STR}, ["run_id"]))
def _get_run_insights(ctx: ToolContext, args: dict) -> Any:
    out = ctx.backend.get_run_insights(args["run_id"])
    if out is None:
        raise ToolError(f"no run '{args['run_id']}' (or no insights for it)")
    return out


@_tool("list_insight_predictions", "read",
       "ADVISORY per-scenario outcome predictions, riskiest first: "
       "`p_fail_next` / `p_flaky` estimated from run history, with "
       "`n_history` and `top_factors` so thin evidence is visible. Good for "
       "'what should we re-run first / what is likely to break tonight'; "
       "never a reason to skip a run.",
       _obj({"environment": _STR}))
def _list_insight_predictions(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.list_insight_predictions(
        args.get("environment") or None)


@_tool("insight_status", "read",
       "Health of the ADVISORY insight service: corpus size (runs ingested), "
       "the active learned categorizer and when it was trained, prediction "
       "calibration. Call before trusting get_run_insights or predictions: a "
       "thin corpus means weak advice.",
       _obj({}))
def _insight_status(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.insight_status()


@_tool("get_scenario_prediction", "read",
       "ADVISORY outcome prediction for ONE scenario: `p_fail_next`, "
       "`p_flaky`, `n_history` and `top_factors`, optionally for one "
       "environment. Use for 'is this scenario likely to fail again'; never "
       "a reason to skip a run.",
       _obj({"scenario_id": _STR, "environment": _STR}, ["scenario_id"]))
def _get_scenario_prediction(ctx: ToolContext, args: dict) -> Any:
    out = ctx.backend.get_scenario_prediction(
        args["scenario_id"], args.get("environment") or None)
    if out is None:
        raise ToolError(
            f"no recorded outcomes for scenario '{args['scenario_id']}'")
    return out


@_tool("list_insight_categories", "read",
       "The failure taxonomy the insight service learned from run history: "
       "category id, label, size, example messages. Use it to name a failure "
       "category the way the platform already does.",
       _obj({}))
def _list_insight_categories(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.list_insight_categories()


@_tool("train_insights", "execute",
       "Ingest newly completed runs into the insight corpus and (re)fit the "
       "learned categorizer. Incremental and idempotent; writes only to the "
       "insight service's own model store, never to scenarios, runs or "
       "config. Call it when get_run_insights says the corpus is stale.",
       _obj({}))
def _train_insights(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.train_insights()


@_tool("run_trend", "read",
       "Per-day run-outcome trend from the platform's run history: runs, "
       "passed/failed and the scenario pass-rate per day (most recent `days`, "
       "default 30; optional run `label` to narrow). Deterministic evidence "
       "for 'is the network getting better or worse'.",
       _obj({"days": {"type": "integer"}, "label": _STR}))
def _run_trend(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.run_trend(int(args.get("days") or 30), args.get("label") or None)


@_tool("run_flakiness", "read",
       "Scenarios that both passed and failed within the window, ranked by "
       "flip score (1.0 = alternating every run), with runs/passed/failed "
       "counts and last status. Deterministic, from run history; a scenario "
       "that always fails is a regression (see get_run_regression), not flaky.",
       _obj({"days": {"type": "integer"}, "label": _STR,
             "min_runs": {"type": "integer"}}))
def _run_flakiness(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.run_flakiness(
        int(args.get("days") or 30), args.get("label") or None,
        int(args.get("min_runs") or 3))


# =============================================================================
# WRITE tools (journalled, guard-railed)
#
# Order inside every update/delete handler: capture `before`, record the
# journal entry, THEN write. With a write-through `ChangeJournal.on_record`
# the entry is durable before the change exists, and a failure to persist it
# refuses the change. A record whose write then fails restores to the state
# that already holds, which is harmless. Creates record after the write
# because the key is the id the write assigns.
# =============================================================================

@_tool("upsert_connection", "write",
       "Create or update an adapter connection. `config` holds the connection "
       "fields (adapter, protocol, host, port, …).",
       _obj({"name": _STR, "config": {"type": "object"}}, ["name", "config"]))
def _upsert_connection(ctx: ToolContext, args: dict) -> Any:
    name = args["name"]
    before = ctx.backend.get_connection_material(name)
    # A model only ever sees masks. One it sends back stands for the secret
    # this connection already holds; one with nothing behind it (made up, or
    # copied from another record) is refused before anything is journalled,
    # or the mask itself would be saved as the credential.
    config, unresolved = unmask_doc(args.get("config") or {}, secret_index(before or {}))
    if unresolved:
        raise GuardrailError(
            f"masked value with no stored secret behind it at: {', '.join(unresolved)}. "
            "Leave a field out of the masked document unchanged to keep its secret, "
            "or ask the user to set the real value in the portal")
    verb = "updated" if before else "created"
    ctx.journal.record("upsert_connection", "connection", name,
                       f"{verb} connection '{name}'", before)
    saved = ctx.backend.put_connection(name, config)
    return {"saved": saved, "action": verb}


#: scenarios named in a refused delete (the count says how many there are)
_MAX_NAMED_USES = 5


def _connection_in_use(ctx: ToolContext, name: str) -> str | None:
    """Why ``name`` cannot be deleted, or None. The answer comes from the
    registry's index, which applies the run's own rule (ADR-0022, defect 2):
    a step that picks the connection, a step that picks a group it is a
    member of, and a step with no pick when the connection is the default of
    its type. When the registry cannot say, the delete is refused: a guard
    that cannot see is not a guard that passes."""
    try:
        usage = ctx.backend.connection_usage(name)
    except Exception as exc:  # noqa: BLE001 - any failure refuses the delete
        return (f"cannot check which scenarios use connection '{name}' ({exc}); "
                "nothing was deleted")
    if not isinstance(usage, dict) or not isinstance(usage.get("scenarios"), list):
        return (f"cannot check which scenarios use connection '{name}' "
                "(the registry gave no usage answer); nothing was deleted")
    uses = usage["scenarios"]
    if not uses:
        return None
    named = ", ".join(
        f"'{u.get('name') or u.get('id')}'"
        + (" (as the default of its type)" if u.get("how") == ["default"] else "")
        for u in uses[:_MAX_NAMED_USES]
    )
    more = f" and {len(uses) - _MAX_NAMED_USES} more" if len(uses) > _MAX_NAMED_USES else ""
    return (f"connection '{name}' is still used by {len(uses)} scenario(s): {named}{more}. "
            "Repoint or remove those steps first")


@_tool("delete_connection", "write",
       "Delete an adapter connection. Refused while a scenario still reaches "
       "it: by a step that picks it, by a group it is a member of, or as the "
       "default connection of a step's type.",
       _obj({"name": _STR}, ["name"]))
def _delete_connection(ctx: ToolContext, args: dict) -> Any:
    name = args["name"]
    before = ctx.backend.get_connection_material(name)
    if before is None:
        raise ToolError(f"no connection '{name}'")
    in_use = _connection_in_use(ctx, name)
    if in_use:
        raise GuardrailError(in_use)
    ctx.journal.record("delete_connection", "connection", name,
                       f"deleted connection '{name}'", before)
    ctx.backend.delete_connection(name)
    return {"deleted": name}


@_tool("save_table", "write",
       "Create or replace a data table. `draft` is a DataTableDraft (rows, …).",
       _obj({"name": _STR, "draft": {"type": "object"}}, ["name", "draft"]))
def _save_table(ctx: ToolContext, args: dict) -> Any:
    name = args["name"]
    before = ctx.backend.get_table(name)
    verb = "updated" if before else "created"
    ctx.journal.record("save_table", "table", name, f"{verb} table '{name}'", before)
    saved = ctx.backend.put_table(name, args.get("draft") or {})
    return {"saved": saved, "action": verb}


@_tool("delete_table", "write", "Delete a data table.",
       _obj({"name": _STR}, ["name"]))
def _delete_table(ctx: ToolContext, args: dict) -> Any:
    name = args["name"]
    before = ctx.backend.get_table(name)
    if before is None:
        raise ToolError(f"no table '{name}'")
    ctx.journal.record("delete_table", "table", name, f"deleted table '{name}'", before)
    ctx.backend.delete_table(name)
    return {"deleted": name}


@_tool("set_global_variables", "write",
       "Replace global variables. `secrets` lists names whose values are secret.",
       _obj({"variables": {"type": "object"},
             "secrets": {"type": "array", "items": _STR}}, ["variables"]))
def _set_global_variables(ctx: ToolContext, args: dict) -> Any:
    before = ctx.backend.get_global_variables()
    ctx.journal.record("set_global_variables", "variables", "global",
                       "replaced global variables", before)
    saved = ctx.backend.set_global_variables(
        args.get("variables") or {}, args.get("secrets") or [])
    return saved


@_tool("create_starter_flow", "write",
       "Create a starter flow. `draft` is a StarterFlowDraft (label, steps, …).",
       _obj({"draft": {"type": "object"}}, ["draft"]))
def _create_starter_flow(ctx: ToolContext, args: dict) -> Any:
    created = ctx.backend.create_starter_flow(args.get("draft") or {})
    fid = created.get("id")
    ctx.journal.record("create_starter_flow", "starter_flow", fid,
                       f"created starter flow '{fid}'", None)
    return {"saved": created}


@_tool("delete_starter_flow", "write",
       "Delete a starter flow. Builtins are protected.",
       _obj({"fid": _STR}, ["fid"]))
def _delete_starter_flow(ctx: ToolContext, args: dict) -> Any:
    fid = args["fid"]
    before = ctx.backend.get_starter_flow(fid)
    if before is None:
        raise ToolError(f"no starter flow '{fid}'")
    ctx.journal.record("delete_starter_flow", "starter_flow", fid,
                       f"deleted starter flow '{fid}'", before)
    ctx.backend.delete_starter_flow(fid)   # GuardrailError for builtins
    return {"deleted": fid}


# -- scenarios -------------------------------------------------------------------

def _scenario_summary(d: dict | None) -> dict:
    d = d or {}
    steps = d.get("steps")
    return {"id": d.get("id"), "name": d.get("name"),
            "version": d.get("version"),
            "steps": len(steps) if steps is not None else d.get("step_count", 0),
            "project_id": d.get("project_id")}


def _validated_scenario(ctx: ToolContext, args: dict) -> dict:
    draft = args.get("scenario") or {}
    result = ctx.backend.validate_scenario(draft)
    if not result.get("valid", True):
        issues = "; ".join(str(i) for i in result.get("issues", []))
        raise ToolError(f"scenario is invalid: {issues}")
    return draft


@_tool("create_scenario", "write",
       "Create and save a new scenario. `scenario` is a ScenarioDraft; it is "
       "validated first and rejected if invalid. Optionally place it in "
       "`project_id`.",
       _obj({"scenario": {"type": "object"}, "project_id": _STR, "comment": _STR},
            ["scenario"]))
def _create_scenario(ctx: ToolContext, args: dict) -> Any:
    draft = _validated_scenario(ctx, args)
    created = ctx.backend.create_scenario(
        draft, args.get("project_id"),
        args.get("comment") or "created via assistant")
    ctx.journal.record("create_scenario", "scenario", created.get("id"),
                       f"created scenario '{created.get('name')}'", None)
    return _scenario_summary(created)


@_tool("update_scenario", "write",
       "Replace an existing scenario with a new (validated) draft.",
       _obj({"scenario_id": _STR, "scenario": {"type": "object"}, "comment": _STR},
            ["scenario_id", "scenario"]))
def _update_scenario(ctx: ToolContext, args: dict) -> Any:
    sid = args["scenario_id"]
    before = ctx.backend.get_scenario(sid)
    if before is None:
        raise ToolError(f"no scenario '{sid}'")
    draft = _validated_scenario(ctx, args)
    ctx.journal.record("update_scenario", "scenario", sid,
                       f"updated scenario '{draft.get('name') or before.get('name')}'", before)
    updated = ctx.backend.update_scenario(
        sid, draft, args.get("comment") or "updated via assistant")
    return _scenario_summary(updated)


# -- networks ---------------------------------------------------------------------

@_tool("save_network", "write",
       "Create or replace a network (network flow). `network` is a "
       "NetworkFlowDraft; it is validated (incl. participant-flow/group "
       "references) before saving. Edges mean 'sends traffic to' — callees "
       "start first. Start/stop stays with the operator (portal or API).",
       _obj({"network_id": _STR, "network": {"type": "object"}},
            ["network_id", "network"]))
def _save_network(ctx: ToolContext, args: dict) -> Any:
    nid = args["network_id"]
    net = args.get("network") or {}
    errors = _issue_errors(ctx.backend.validate_network(net))
    if errors:
        raise ToolError("network is invalid: " + "; ".join(errors))
    before = ctx.backend.get_network(nid)
    verb = "updated" if before else "created"
    ctx.journal.record("save_network", "network_flow", nid,
                       f"{verb} network '{net.get('name') or nid}'", before)
    saved = ctx.backend.put_network(nid, net)
    return {"saved": _network_summary(saved), "action": verb}


@_tool("delete_network", "write",
       "Delete a network (network flow). Does not touch the participant "
       "flows / scenarios / simulators it referenced.",
       _obj({"network_id": _STR}, ["network_id"]))
def _delete_network(ctx: ToolContext, args: dict) -> Any:
    nid = args["network_id"]
    before = ctx.backend.get_network(nid)
    if before is None:
        raise ToolError(f"no network '{nid}'")
    ctx.journal.record("delete_network", "network_flow", nid,
                       f"deleted network '{nid}'", before)
    ctx.backend.delete_network(nid)
    return {"deleted": nid}


# =============================================================================
# EXECUTE tools (playground, ADR-0007 — ad-hoc traffic; never journalled)
# =============================================================================

@_tool("playground_targets", "read",
       "Everything callable ad-hoc RIGHT NOW, merged from the live registries: "
       "registered connections (× their override-matrix environments), running "
       "simulators, network participants (incl. port-less NATS subjects), "
       "participant groups, and local function families (crypto ops). Also "
       "carries `samples`: ready-made example interactions per element family "
       "(samples.wire[protocol-or-adapter] for wire targets, "
       "samples.functions.crypto per operation) — start from one instead of "
       "hand-building a payload. Read this before playground_execute to pick "
       "a target by reference.",
       _obj({}))
def _playground_targets(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.playground_targets()


@_tool("playground_execute", "execute",
       "Fire ONE ad-hoc message/command at a target BY REFERENCE — no scenario "
       "authoring needed. `target` is {kind: connection|group|simulator|"
       "participant|raw|function, id, environment?, host?, port?, protocol?}. "
       "The platform resolves the reference server-side (connection ⊕ override "
       "matrix; secrets never leave the server) and delegates to the worker "
       "engine; echoed request/response payloads come back MASKED. "
       "`message_format_id` pins the ISO 8583 dialect. This sends REAL traffic "
       "to the resolved endpoint (and inflates a running simulator's stats — "
       "hits are tagged); it never starts or stops anything.",
       _obj({"target": {"type": "object"}, "action": _STR,
             "payload": {"type": "object"}, "message_format_id": _STR,
             "label": _STR},
            ["target", "action"]))
def _playground_execute(ctx: ToolContext, args: dict) -> Any:
    return ctx.backend.playground_execute(
        args.get("target") or {}, args["action"], args.get("payload") or {},
        args.get("message_format_id"), args.get("label"))


@_tool("start_load_run", "execute",
       "Start a distributed load test and return its `run_id` (status "
       "'running'). Resolve the transaction like a normal run — `scenario_ids` "
       "(saved) or inline `scenarios`, plus `environment_name` — then drive it "
       "across `workers` processes under a `profile_type`: steady | ramp | "
       "spike | soak. `target_tps` is the steady rate; ramp/spike/soak knobs "
       "(start_tps, end_tps, ramp_s, spike_tps, connections, …) go in `extra`. "
       "This fires REAL traffic at the resolved endpoints; it is not journalled "
       "(nothing to restore — the run drains on `duration_s` or stops from the "
       "portal). Provider connections marked external are refused by design. "
       "Poll get_load_run(run_id) until status is 'completed' for the metrics.",
       _obj({"scenario_ids": {"type": "array", "items": _STR},
             "scenarios": {"type": "array", "items": {"type": "object"}},
             "environment_name": _STR,
             "profile_type": _STR,
             "duration_s": {"type": "number"},
             "workers": {"type": "integer"},
             "target_tps": {"type": "number"},
             "label": _STR,
             "extra": {"type": "object"}}))
def _start_load_run(ctx: ToolContext, args: dict) -> Any:
    if not args.get("scenario_ids") and not args.get("scenarios"):
        raise ToolError("start_load_run needs scenario_ids or inline scenarios")
    body: dict = {
        "type": args.get("profile_type") or "steady",
        "duration_s": float(args.get("duration_s") or 60.0),
        "workers": int(args.get("workers") or 1),
        "target_tps": float(args.get("target_tps") or 0.0),
    }
    if args.get("scenario_ids"):
        body["scenario_ids"] = args["scenario_ids"]
    if args.get("scenarios"):
        body["scenarios"] = args["scenarios"]
    if args.get("environment_name"):
        body["environment_name"] = args["environment_name"]
    if args.get("label"):
        body["label"] = args["label"]
    extra = args.get("extra")
    if extra is not None and not isinstance(extra, dict):
        # dict.update also takes a list of pairs, which no scope check reads
        raise ToolError("start_load_run: extra must be an object")
    if extra:
        body.update(extra)
    return ctx.backend.start_load_run(body)


def _load_run_environment(args: dict) -> Any:
    """The ``environment_name`` :func:`_start_load_run` puts in the load body:
    the top-level arg, replaced by ``extra``'s when ``extra`` carries the key.
    ``environment`` / ``env`` strings are not read by the handler, so they do
    not name where the run lands (pinned by a test)."""
    name = args.get("environment_name") or None
    extra = args.get("extra")
    if isinstance(extra, dict) and "environment_name" in extra:
        name = extra["environment_name"]
    return name


# -- scoped toolkit (ADR-0010: agents get tools only through this) --------------

#: Tools whose results carry data that originated outside the registry —
#: runtime state, captured traffic, simulator output, model advice. Their
#: results are wrapped as untrusted so a runner never treats content found in
#: them as instructions (prompt-injection boundary).
#:
#: Since the ADR-0010 security review (2026-09-24) this is every read and
#: execute tool: registry content is authored by users and by other agents
#: (a scenario description is as good a place for an injected directive as a
#: captured message), so nothing a tool returns is ever an instruction.
UNTRUSTED_RESULT_TOOLS: frozenset[str] = frozenset(
    n for n, t in REGISTRY.items() if t.tier in ("read", "execute")
)


def mask_secrets(node: Any) -> Any:
    """Deep copy of ``node`` with every non-empty string under a secret-named
    key (``password``, ``api_key``, ``*_secret``, ...; see
    :func:`payprobe_common.crypto.is_secret_key`) replaced by
    ``<secret:fingerprint>``. Applied to every tool result before the model
    sees it and to heartbeat records before an API caller does: a credential
    the registry holds never reaches an LLM provider or a viewer (CLAUDE.md
    invariant #8). The journal keeps plaintext, SecretBox-encrypted at rest,
    because restore needs the real value."""
    if isinstance(node, dict):
        out: dict = {}
        for k, v in node.items():
            if is_secret_key(str(k)) and isinstance(v, str) and v:
                # a value that is already a mask (the registry routes return
                # connections masked) is kept: masking it again would replace
                # the fingerprint a save resolves by a fingerprint of the mask
                out[k] = v if mask_fingerprint(v) else f"<secret:{fingerprint(v)}>"
            else:
                out[k] = mask_secrets(v)
        return out
    if isinstance(node, list):
        return [mask_secrets(v) for v in node]
    return node

#: Arg names that name a project or an environment (top level, or one level
#: down inside ``spec`` / ``target``), used by the write-scope check.
_SCOPE_PROJECT_KEYS = ("project_id", "project")
_SCOPE_ENV_KEYS = ("environment", "environment_name", "env")
#: execute tools that start traffic on an environment and fall back to the
#: orchestrator's default one when the call names none, each with the function
#: that says which environment name the call really sends
_RUNS_ON_ENVIRONMENT: dict[str, Callable[[dict], Any]] = {
    "start_load_run": _load_run_environment,
}

#: How much of a tool result the model may see (bytes of JSON).
DEFAULT_RESULT_CAP = 64 * 1024


def tiers_for_mode(mode: str) -> tuple[str, ...]:
    """``advisor`` and ``plan`` may only *execute* the read tier (plan mode
    shows write schemas so the model can propose exact calls, but dispatch
    refuses them); ``full`` executes everything."""
    return ALL_TIERS if mode == "full" else ("read",)


@dataclass(frozen=True)
class ToolScope:
    """The per-agent grant a runner builds from its registry entry."""

    allow: frozenset[str]
    mode: str = "plan"
    projects: tuple[str, ...] = ()
    environments: tuple[str, ...] = ()
    result_cap: int = DEFAULT_RESULT_CAP
    #: ``start_load_run`` above this rate (target / end / spike tps) is refused
    #: here; heavier load only through an approved workflow step (ADR-0010
    #: ``AGENT_LOAD_APPROVAL_TPS``). None = no cap.
    load_tps_cap: int | None = None

    @property
    def tiers(self) -> tuple[str, ...]:
        return tiers_for_mode(self.mode)

    def schemas(self) -> list[dict]:
        """The schemas this agent may see: allowlisted tools only. In plan
        mode the write schemas are visible (the model proposes exact calls),
        in advisor mode only the read tier is."""
        visible = ALL_TIERS if self.mode in ("plan", "full") else ("read",)
        return [{"name": t.name, "description": t.description,
                 "parameters": t.parameters}
                for t in tools_for(visible) if t.name in self.allow]


def _scope_values(args: dict, keys: tuple[str, ...]) -> list[str]:
    found: list[str] = []
    for k in keys:
        v = args.get(k)
        if isinstance(v, str) and v:
            found.append(v)
    for nested in ("spec", "target", "extra"):  # `extra` is merged into the load body
        inner = args.get(nested)
        if isinstance(inner, dict):
            for k in keys:
                v = inner.get(k)
                if isinstance(v, str) and v:
                    found.append(v)
    return found


def _inline_environment(args: dict) -> bool:
    """True when the call carries an environment *document* (anything that is
    not a name) under an environment key, at the top or inside ``spec`` /
    ``target`` / ``extra``. The orchestrator prefers such a document over
    ``environment_name``, so it cannot be held to a scope that lists names."""
    for holder in (args, *(args.get(n) for n in ("spec", "target", "extra"))):
        if not isinstance(holder, dict):
            continue
        for k in _SCOPE_ENV_KEYS:
            v = holder.get(k)
            if v is not None and not isinstance(v, str):
                return True
    return False


def _outside(values: list[str], allowed: tuple[str, ...]) -> str | None:
    if "*" in allowed:
        return None
    for v in values:
        if v not in allowed:
            return v
    return None


def check_write_scope(scope: ToolScope, spec: ToolSpec, args: dict) -> str | None:
    """Reason a write/execute call is outside the agent's write scope, or None.

    Rules (deliberately simple, enforced here rather than in prompts):

    * read-tier tools are never scope-checked;
    * a call naming a project or environment must name one in scope
      (``"*"`` in the scope list allows any);
    * a write that names neither (connections, tables, starter flows,
      variables: global registry objects) needs ``"*"`` in ``projects``;
    * under a scope limited to named environments (no ``"*"``), a call may
      not carry an inline environment document, and a tool that starts
      traffic on an environment (``_RUNS_ON_ENVIRONMENT``) must name one in
      scope under the key its handler sends: without a name the orchestrator
      runs it on its default environment.
    """
    if spec.tier == "read":
        return None
    projects = _scope_values(args, _SCOPE_PROJECT_KEYS)
    envs = _scope_values(args, _SCOPE_ENV_KEYS)
    if bad := _outside(projects, scope.projects):
        return f"project '{bad}' is outside this agent's write scope"
    if bad := _outside(envs, scope.environments):
        return f"environment '{bad}' is outside this agent's write scope"
    if "*" not in scope.environments:
        if _inline_environment(args):
            return ("an inline environment cannot be held to this agent's write scope; "
                    "name a saved environment")
        if lands_on := _RUNS_ON_ENVIRONMENT.get(spec.name):
            name = lands_on(args)
            if not isinstance(name, str) or not name:
                return (f"{spec.name} names no environment in environment_name and this "
                        "agent's write scope is limited to named environments")
            if name not in scope.environments:
                return f"environment '{name}' is outside this agent's write scope"
    if not projects and not envs and "*" not in scope.projects:
        return "global registry writes need '*' in the agent's project scope"
    return None


def _cap_result(result: Any, cap: int) -> tuple[Any, bool]:
    import json as _json
    try:
        blob = _json.dumps(result, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        blob = str(result)
    if len(blob.encode("utf-8")) <= cap:
        return result, False
    cut = blob.encode("utf-8")[:cap].decode("utf-8", "ignore")
    return {"truncated_json": cut, "note": f"result exceeded {cap} bytes and was cut"}, True


#: the one tool that fires real traffic; its rate knobs, top level or in `extra`
_LOAD_TOOL = "start_load_run"
_LOAD_RATE_KEYS = ("target_tps", "end_tps", "spike_tps", "start_tps", "base_tps")


def requested_tps(args: dict) -> float:
    """The highest rate a ``start_load_run`` call asks for (0 if none). A
    nan/inf value, which would slip past every ``> cap`` comparison, counts
    as unbounded."""
    peak = 0.0
    for holder in (args, args.get("extra") if isinstance(args.get("extra"), dict) else {}):
        for k in _LOAD_RATE_KEYS:
            v = holder.get(k)
            if isinstance(v, bool):
                continue
            if isinstance(v, str):
                try:
                    v = float(v)
                except ValueError:
                    continue
            if isinstance(v, (int, float)):
                if not _math.isfinite(float(v)):
                    return float("inf")
                peak = max(peak, float(v))
    return peak


def check_load_cap(scope: ToolScope, name: str, args: dict) -> str | None:
    """Refusal reason when a load run asks for more than the scope's cap.

    Load is the one agent action that reaches real endpoints at volume, so a
    heartbeat may only start it below ``AGENT_LOAD_APPROVAL_TPS``; anything
    heavier goes through a workflow ``tool`` node behind an ``approval``
    (the engine builds that scope without a cap)."""
    if name != _LOAD_TOOL or not scope.load_tps_cap:
        return None
    peak = requested_tps(args)
    if peak > scope.load_tps_cap:
        return (f"load at {peak:g} tps exceeds this agent's cap of "
                f"{scope.load_tps_cap} tps (AGENT_LOAD_APPROVAL_TPS): heavier load "
                "needs an approved workflow step, not a heartbeat")
    return None


def scoped_dispatch(ctx: ToolContext, scope: ToolScope, name: str,
                    args: dict | None = None) -> dict:
    """:func:`dispatch` behind an agent's grant. Same envelope, plus:

    * a tool outside ``scope.allow`` is refused (``guardrail: True``) even if
      the model somehow names it (schemas are filtered too, defense in depth);
    * tiers follow ``scope.mode`` — a write in plan mode is refused with the
      "describe it in your plan" hint so the runner can record a *proposed*
      call instead;
    * write/execute calls are checked against the write scope;
    * results have secret-named values masked (:func:`mask_secrets`), are
      capped and, for :data:`UNTRUSTED_RESULT_TOOLS` (every read and execute
      tool), wrapped as ``{"kind": "untrusted", "source": <tool>, "data": ...}``.
    """
    args = args or {}
    if name not in scope.allow:
        return {"tool": name, "ok": False, "guardrail": True,
                "error": f"tool '{name}' is not in this agent's allowlist"}
    spec = REGISTRY.get(name)
    if spec is None:
        return {"tool": name, "ok": False, "guardrail": False,
                "error": f"unknown tool '{name}'"}
    if spec.tier in scope.tiers:
        if reason := check_write_scope(scope, spec, args):
            return {"tool": name, "ok": False, "guardrail": True, "error": reason}
        if reason := check_load_cap(scope, name, args):
            return {"tool": name, "ok": False, "guardrail": True, "error": reason}
    out = dispatch(ctx, name, args, tiers=scope.tiers)
    if out.get("ok"):
        result, truncated = _cap_result(mask_secrets(out.get("result")), scope.result_cap)
        if name in UNTRUSTED_RESULT_TOOLS:
            result = {"kind": "untrusted", "source": name, "data": result}
        out["result"] = result
        if truncated:
            out["truncated"] = True
    return out
