"""Workflow engine (ADR-0010 phase 3): a persisted state machine over the DAG.

A run is a row in ``agent_hub_runs`` whose ``node_states`` and ``results`` are
the whole truth: the row is saved after every node that starts or finishes, so
a process that dies mid-run is resumed by :meth:`Engine.reconcile` from the
row alone. Nothing lives only in memory except the per-run asyncio lock.

The human gate is enforced here as well as at publish time (ADR-0010 D3): a
``full``-mode task or a write/execute ``tool`` node outside ``mock`` runs only
when every edge that actually fired into it descends from an ``approval`` that
a human decided ``approved`` in this run. A gate a condition skipped, one
reached on its ``rejected`` edge, or an agent republished as ``full`` after
the workflow was validated therefore never executes a write.

Node semantics:

* ``agent_task``   one heartbeat of the referenced agent (the same code path as
                   ``POST /agents/{name}/wake``), under the node's narrowed mode,
                   with ``input`` rendered from the run context. A plan-mode
                   task that proposed writes leaves a durable plan artifact.
* ``tool``         one ``scoped_dispatch`` under the invoking user's token, the
                   journal kept on the node state.
* ``condition``    :func:`agent_hub.exprs.evaluate`; edges labelled ``when:
                   "true"`` / ``"false"`` route on the value.
* ``approval``     a row in ``agent_hub_approvals``; the run parks as
                   ``waiting`` until a human with one of ``roles`` decides.
                   Unlabelled edges follow ``approved``; ``when: "rejected"``
                   edges take the other path; with none, the run ends
                   ``rejected``.
* ``parallel`` / ``join``  pass-through markers: any node with several
                   predecessors already waits for all of them.
* ``run``          (ADR-0020) starts a scenario run or a load run on the
                   platform and waits for its verdict. Always below an
                   approved gate; the request is rendered when that gate is
                   requested and sent unchanged afterwards. The node is
                   ``starting`` (saved before the POST), then ``running`` with
                   the platform run id on the row while a watcher polls. A red
                   verdict is data (``passed: false``); the node fails only
                   when the start is refused, the run vanishes or the wait
                   times out. The engine stops the platform runs it started
                   when the workflow run is cancelled or fails, and no others.

Who a node acts as: the user who started the run, or, when a trigger started
it, the human who approved the nearest gate on the executed path. A triggered
run therefore reads under a role-less principal until a human decides a gate.

A node becomes ready when every incoming edge is resolved and at least one
fired; if none fired it is ``skipped`` (and its successors resolve through
it). The run is ``done`` when every node is done or skipped, ``failed`` on the
first failed node, ``cancelled`` on request, ``waiting`` while an approval is
pending.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from payprobe_common import agent_toolkit as tk
from payprobe_common.crypto import default_box

from . import runs
from .alerts import Alerter, extract_json
from .exprs import ExpressionError, evaluate, render
from .models import END, MODE_RANK, AgentSpec, Edge, Node, WorkflowSpec
from .store import Conflict, NotFound, RegistryStore
from .validate import MOCK_ENVIRONMENTS

log = logging.getLogger(__name__)

ACTIVE = ("running", "waiting")
TERMINAL = ("done", "failed", "cancelled", "rejected")

#: launch one heartbeat (the wake code path); returns the row, which may be a
#: refusal (``paused`` / ``budget_exceeded``) or ``coalesced``
HeartbeatLauncher = Callable[..., Awaitable[dict]]
#: a platform backend for a run, acting as ``principal`` (default: the run's)
ToolBackend = Callable[..., Any]

#: node states that are neither finished nor startable
_IN_FLIGHT = ("starting", "running", "waiting", "deferred")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json_maybe(text: str | None) -> Any:
    """The JSON an agent's final answer carries (bare, fenced, or embedded in
    a markdown report), so ``${node.json.field}`` works on real model output."""
    return extract_json(text)


class Engine:
    def __init__(
        self,
        store: RegistryStore,
        alerts: Alerter,
        *,
        launch_heartbeat: HeartbeatLauncher,
        tool_backend: ToolBackend,
        retry_s: float = 5.0,
    ) -> None:
        self.store = store
        self.alerts = alerts
        self.launch_heartbeat = launch_heartbeat
        self.tool_backend = tool_backend
        self.retry_s = retry_s
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()
        self._ticker: asyncio.Task | None = None

    # -- lifecycle -----------------------------------------------------------------

    def start_ticker(self, interval_s: float = 30.0) -> None:
        """Expire timed-out approvals and nudge active runs periodically."""
        if self._ticker is None:
            self._ticker = asyncio.create_task(self._tick_forever(interval_s))

    async def _tick_forever(self, interval_s: float) -> None:
        while True:
            await asyncio.sleep(interval_s)
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - a tick must never kill the ticker
                log.exception("engine tick failed")

    async def tick(self) -> None:
        for ap in await self.store.expire_approvals():
            await self._approval_expired(ap)
        # the restart watchdog, on the tick as well as at startup: a heartbeat
        # orphaned inside its wall clock would otherwise stand until the next
        # restart, and every run waiting on it with it
        for hb in await self.store.reconcile_running():
            self.alerts.emit_for(hb, mode=None)

    def stop(self) -> None:
        if self._ticker:
            self._ticker.cancel()
            self._ticker = None
        for t in list(self._tasks):
            t.cancel()
        self._tasks.clear()

    async def reconcile(self) -> list[str]:
        """Resume every active run from its row (startup). Running agent tasks
        are re-attached to their heartbeat; deferred nodes retry; then each
        run advances. Returns the run ids touched."""
        touched: list[str] = []
        await self.tick()
        for run in await self.store.active_runs():
            async with self._lock(run["id"]):
                states = run["node_states"]
                for nid, st in states.items():
                    if st.get("status") == "running" and st.get("heartbeat_id"):
                        self._spawn(self._watch_heartbeat(run["id"], nid, st["heartbeat_id"]))
                    elif st.get("status") == "running" and st.get("platform_run"):
                        self._spawn(self._watch_platform_run(run["id"], nid))
                    elif st.get("status") == "starting":
                        # the POST may or may not have landed: never start twice
                        self._finish(
                            st,
                            "start outcome unknown after a restart; not replayed "
                            "(check the orchestrator's run list)",
                            "failed",
                        )
                    elif st.get("status") == "deferred":
                        st["status"] = "pending"
                await self.store.save_run(
                    run["id"], status=run["status"], node_states=states, results=run["results"]
                )
            await self.advance(run["id"])
            touched.append(run["id"])
        return touched

    # -- public operations ------------------------------------------------------------

    async def start(
        self,
        workflow: str,
        version: int,
        spec: WorkflowSpec,
        spec_sha256: str,
        *,
        inputs: dict,
        caller: dict,
        trigger: str | None = None,
    ) -> dict:
        """Create a run and advance it. ``trigger`` names the unattended
        source (``schedule:<i>`` / ``event:<name>``) when no human started it."""
        run = await self.store.create_run(
            {
                "id": uuid.uuid4().hex,
                "workflow": workflow,
                "version": version,
                "spec_sha256": spec_sha256,
                "inputs": inputs,
                "node_states": {n.id: {"status": "pending"} for n in spec.nodes},
                "results": {},
                "invoked_by": str(caller.get("sub") or "anonymous"),
                # what the heartbeat launcher needs to tell a human from a
                # service: sub, roles, and the dev/test marker (never svc/static)
                "principal": {
                    "sub": caller.get("sub"),
                    "roles": caller.get("roles") or [],
                    **({"dev": True} if caller.get("dev") else {}),
                    **({"trigger": trigger} if trigger else {}),
                },
            }
        )
        await self.advance(run["id"])
        return await self.store.get_run(run["id"])

    async def cancel(self, run_id: str) -> dict:
        await self.store.request_run_cancel(run_id)
        async with self._lock(run_id):
            run = await self.store.get_run(run_id)
            if run["status"] not in ACTIVE:
                return run
            return await self._cancel_locked(run)

    async def decide(
        self,
        ap_id: str,
        decision: str,
        by: str,
        note: str = "",
        *,
        roles: list[str] | None = None,
        dev: bool = False,
    ) -> dict:
        """Record a human decision on a pending approval and move the run on.
        ``roles`` (and the dev marker) are the decider's: a node below this
        gate in a triggered run acts on their behalf (ADR-0020)."""
        ap = await self.store.decide_approval(ap_id, decision, by, note)
        async with self._lock(ap["run_id"]):
            run = await self.store.get_run(ap["run_id"])
            if run["status"] not in ACTIVE:
                return ap
            states, results = run["node_states"], run["results"]
            st = states.setdefault(ap["node_id"], {})
            if st.get("approval_id") not in (None, ap["id"]):
                return ap  # a stale approval for a node that has moved on
            self._finish(st, None, "done")
            results[ap["node_id"]] = {
                "decision": decision,
                "by": by,
                "note": note or None,
                "roles": list(roles or []),
                "at": _now(),
                **({"dev": True} if dev else {}),
            }
            status = run["status"]
            error = None
            if decision == "rejected":
                spec = await self._spec(run)
                takes_rejection = any(
                    e.from_ == ap["node_id"] and (e.when or "").lower() == "rejected"
                    for e in spec.edges
                )
                if not takes_rejection:
                    status, error = "rejected", f"approval '{ap['node_id']}' rejected by {by}"
            await self.store.save_run(
                run["id"], status=status, node_states=states, results=results, error=error
            )
        await self.advance(ap["run_id"])
        return ap

    # -- the state machine ------------------------------------------------------------

    async def advance(self, run_id: str) -> dict:
        """Run every node that is ready, until nothing more can move."""
        async with self._lock(run_id):
            run = await self.store.get_run(run_id)
            if run["status"] not in ACTIVE:
                return run
            if run.get("cancel_requested"):
                return await self._cancel_locked(run)
            spec = await self._spec(run)
            states, results = run["node_states"], run["results"]
            by_id = {n.id: n for n in spec.nodes}
            incoming: dict[str, list[Edge]] = {n.id: [] for n in spec.nodes}
            for e in spec.edges:
                if e.to != END and e.to in incoming:
                    incoming[e.to].append(e)

            moved = True
            while moved:
                moved = False
                for node in spec.nodes:
                    st = states.setdefault(node.id, {"status": "pending"})
                    if st["status"] != "pending":
                        continue
                    fired, resolved = False, True
                    for e in incoming[node.id]:
                        ps = states.get(e.from_, {}).get("status", "pending")
                        if ps == "pending" or ps in _IN_FLIGHT:
                            resolved = False
                            break
                        if ps == "done" and self._edge_fires(e, by_id[e.from_], results):
                            fired = True
                    if not resolved:
                        continue
                    if incoming[node.id] and not fired:
                        self._finish(st, None, "skipped")
                        moved = True
                        continue
                    await self._start_node(run, spec, node, states, results)
                    moved = True
                    # persist before the next node: a tool node has already
                    # written and journalled, an agent task's heartbeat is
                    # running; a crash here must not replay either
                    status, error = self._run_status(states)
                    await self.store.save_run(
                        run_id, status=status, node_states=states, results=results, error=error
                    )

            status, error = self._run_status(states)
            if status == "failed":
                # one failed node ends the run: stop what is still running in
                # parallel and close any gate a human might still decide
                await self._stop_siblings(run, states)
            saved = await self.store.save_run(
                run_id, status=status, node_states=states, results=results, error=error
            )
            if status == "failed":
                self.alerts.emit("run.failed", self._run_payload(saved))
            return saved

    async def _stop_siblings(self, run: dict, states: dict) -> None:
        for st in states.values():
            if st.get("status") == "running" and st.get("heartbeat_id"):
                try:
                    await self.store.request_cancel(st["heartbeat_id"])
                except (Conflict, NotFound):
                    pass
            if st.get("status") == "running" and st.get("platform_run"):
                await self._stop_platform_run(run, st)
            if st.get("status") in _IN_FLIGHT:
                self._finish(st, None, "cancelled")
        await self.store.close_pending_approvals(run["id"], "cancelled")

    def _run_status(self, states: dict) -> tuple[str, str | None]:
        for nid, st in states.items():
            if st.get("status") == "failed":
                return "failed", f"node '{nid}': {st.get('error') or 'failed'}"
        if all(st.get("status") in ("done", "skipped") for st in states.values()):
            return "done", None
        if any(st.get("status") == "waiting" for st in states.values()):
            return "waiting", None
        return "running", None

    def _approved_on_path(
        self, node_id: str, spec: WorkflowSpec, states: dict, results: dict
    ) -> bool:
        """Run-time D3: did every edge that fired into ``node_id`` descend
        from an approval a human decided ``approved`` in this run? Mirrors
        :func:`agent_hub.validate.approval_gated` over the executed graph."""
        by_id = {n.id: n for n in spec.nodes}
        preds: dict[str, list[Edge]] = {n.id: [] for n in spec.nodes}
        for e in spec.edges:
            if e.to != END and e.from_ in preds and e.to in preds:
                preds[e.to].append(e)
        memo: dict[str, bool] = {}

        def walk(n: str, stack: frozenset[str]) -> bool:
            if n in memo:
                return memo[n]
            fired = [
                e
                for e in preds[n]
                if states.get(e.from_, {}).get("status") == "done"
                and self._edge_fires(e, by_id[e.from_], results)
            ]
            ok = bool(fired)
            for e in fired:
                src = by_id[e.from_]
                if src.type == "approval" and (
                    (results.get(src.id) or {}).get("decision") == "approved"
                ):
                    continue
                if e.from_ in stack or not walk(e.from_, stack | {n}):
                    ok = False
                    break
            memo[n] = ok
            return ok

        return walk(node_id, frozenset())

    @staticmethod
    def _edge_fires(edge: Edge, source: Node, results: dict) -> bool:
        res = results.get(source.id) or {}
        if source.type == "condition":
            branch = "true" if res.get("value") else "false"
            return (edge.when or "true").lower() == branch
        if source.type == "approval":
            return (edge.when or "approved").lower() == str(res.get("decision") or "")
        return True

    async def _start_node(
        self, run: dict, spec: WorkflowSpec, node: Node, states: dict, results: dict
    ) -> None:
        st = states[node.id]
        st["started_at"] = _now()
        ctx = {"inputs": run["inputs"], **results}
        try:
            if node.type in ("parallel", "join"):
                self._finish(st, None, "done")
                results[node.id] = {}
            elif node.type == "condition":
                value = evaluate(node.expr or "", ctx)
                results[node.id] = {"value": value}
                self._finish(st, None, "done")
            elif node.type == "approval":
                await self._request_approval(run, spec, node, st, states, results)
            elif node.type == "tool":
                await self._run_tool(run, spec, node, st, states, results, ctx)
            elif node.type == "run":
                await self._start_run_node(run, spec, node, st, states, results)
            elif node.type == "agent_task":
                await self._launch_task(run, spec, node, st, states, results, ctx)
        except ExpressionError as exc:
            self._finish(st, str(exc), "failed")
        except Exception as exc:  # noqa: BLE001 - a node failure is data, never a crash
            log.exception("run %s node %s failed", run["id"], node.id)
            self._finish(st, f"{type(exc).__name__}: {exc}", "failed")

    async def _request_approval(
        self, run: dict, spec: WorkflowSpec, node: Node, st: dict, states: dict, results: dict
    ) -> None:
        will_run = self._freeze_run_requests(run, spec, node, states, results)
        ap = await self.store.create_approval(
            {
                "id": uuid.uuid4().hex,
                "run_id": run["id"],
                "node_id": node.id,
                "workflow": run["workflow"],
                "roles": node.roles,
                "timeout_s": node.timeout_s,
                "context": {
                    "inputs": run["inputs"],
                    "results": results,
                    "plans": [
                        r["plan_id"]
                        for r in results.values()
                        if isinstance(r, dict) and r.get("plan_id")
                    ],
                    # ADR-0020: exactly what approving this gate lets run
                    "runs": will_run,
                },
            }
        )
        st["status"] = "waiting"
        st["approval_id"] = ap["id"]
        self.alerts.emit(
            "approval.requested",
            {
                "run_id": run["id"],
                "workflow": run["workflow"],
                "version": run["version"],
                "node_id": node.id,
                "approval_id": ap["id"],
                "roles": node.roles,
                "expires_at": ap.get("expires_at"),
                "invoked_by": run["invoked_by"],
            },
        )

    async def _run_tool(
        self,
        run: dict,
        spec: WorkflowSpec,
        node: Node,
        st: dict,
        states: dict,
        results: dict,
        ctx: dict,
    ) -> None:
        assert node.tool is not None
        tool = tk.REGISTRY.get(node.tool)
        if tool is not None and tool.tier != "read":
            if (await self.store.paused())["paused"]:
                self._finish(st, "agents are paused", "failed")
                return
            # no mock exemption (2026-12-25): the label is a claim the call does
            # not have to honour, so a write/execute tool node always needs a gate
            if not self._approved_on_path(node.id, spec, states, results):
                self._finish(
                    st,
                    f"tool '{node.tool}' is tier '{tool.tier}' and no approved gate is on "
                    "the executed path to it (ADR-0010 D3)",
                    "failed",
                )
                return
        # a node labelled with an environment may only act on that one (the
        # toolkit's write scope refuses a call that names another, carries an
        # inline environment, or starts a load run without naming one)
        envs = (node.environment,) if node.environment else ("*",)
        scope = tk.ToolScope(
            allow=frozenset({node.tool}), mode="full", projects=("*",), environments=envs
        )
        acting = self._acting_principal(run, node.id, spec, states, results)
        tctx = tk.ToolContext(backend=self.tool_backend(run, acting))
        args = render(node.args, ctx)
        if not isinstance(args, dict):
            raise ExpressionError(f"node '{node.id}': args must render to an object")
        loop = asyncio.get_running_loop()
        run_id, node_id = run["id"], node.id

        def journal_sink(rec: dict) -> None:
            # write-through onto the run row before the call executes
            fut = asyncio.run_coroutine_threadsafe(
                self.store.append_node_journal(run_id, node_id, default_box.encrypt_doc(rec)),
                loop,
            )
            fut.result(timeout=10)

        tctx.journal.on_record = journal_sink
        res = await loop.run_in_executor(
            None, lambda: tk.scoped_dispatch(tctx, scope, node.tool, args)
        )
        st["journal"] = default_box.encrypt_doc(tctx.journal.dump())
        results[node.id] = res if isinstance(res, dict) else {"ok": True, "data": res}
        if isinstance(res, dict) and not res.get("ok", True):
            self._finish(st, str(res.get("error") or "tool call failed"), "failed")
        else:
            self._finish(st, None, "done")

    async def _launch_task(
        self,
        run: dict,
        wspec: WorkflowSpec,
        node: Node,
        st: dict,
        states: dict,
        results: dict,
        ctx: dict,
    ) -> None:
        assert node.agent is not None
        hit = await self.store.resolve("agent", node.agent)
        if hit is None:
            self._finish(st, f"cannot resolve agent '{node.agent}'", "failed")
            return
        name, version, raw = hit
        spec = AgentSpec.model_validate(raw)
        mode = node.mode or spec.mode
        if MODE_RANK[mode] > MODE_RANK[spec.mode]:  # the validator forbids this; belt and braces
            mode = spec.mode
        update: dict[str, Any] = {}
        if mode != spec.mode:
            update["mode"] = mode
        if node.environment:
            # the node's environment label narrows the agent's write scope to
            # that environment (it is also what exempts a mock task from the gate)
            ws = spec.write_scope
            envs = (
                [node.environment]
                if ("*" in ws.environments or node.environment in ws.environments)
                else []
            )
            update["write_scope"] = ws.model_copy(update={"environments": envs})
        if update:
            spec = spec.model_copy(update=update)
        gated = False
        if mode == "full" and node.environment not in MOCK_ENVIRONMENTS:
            # run-time D3: the agent's mode is what it is *now* (it may have
            # been republished since the workflow was validated) and the gate
            # must sit on the path that actually fired
            gated = self._approved_on_path(node.id, wspec, states, results)
            if not gated:
                self._finish(
                    st,
                    f"agent '{name}' would run in full mode and no approved gate is on "
                    "the executed path to it (ADR-0010 D3)",
                    "failed",
                )
                return
        ver = await self.store.get_version("agent", name, version)
        rendered = render(node.input, ctx)
        input_text = (
            rendered
            if isinstance(rendered, str)
            else json.dumps(rendered, indent=2, default=str) if rendered else ""
        )
        run_id, node_id = run["id"], node.id
        row = await self.launch_heartbeat(
            name=name,
            version=version,
            spec=spec,
            spec_sha256=ver["spec_sha256"],
            caller=self._acting_principal(run, node.id, wspec, states, results),
            input_text=input_text,
            wake="event",
            on_done=lambda hb: self._heartbeat_done(run_id, node_id, hb),
            subject=f"wfrun:{run_id}",
            gated=gated,
        )
        st["mode"] = mode
        st["agent"] = f"{name}@{version}"
        if row.get("coalesced"):
            # the agent is busy with another wake: try again shortly
            st["status"] = "deferred"
            st["retry_at"] = time.time() + self.retry_s
            self._spawn(self._retry_later(run_id, node_id))
            return
        st["heartbeat_id"] = row["id"]
        if row["status"] == "running":
            st["status"] = "running"
        else:  # refused before running (paused / budget): recorded, never ran
            self._finish(st, row.get("error") or row["status"], "failed")

    async def _retry_later(self, run_id: str, node_id: str) -> None:
        await asyncio.sleep(self.retry_s)
        async with self._lock(run_id):
            run = await self.store.get_run(run_id)
            st = run["node_states"].get(node_id) or {}
            if run["status"] in ACTIVE and st.get("status") == "deferred":
                st["status"] = "pending"
                st.pop("retry_at", None)
                await self.store.save_run(
                    run_id,
                    status=run["status"],
                    node_states=run["node_states"],
                    results=run["results"],
                )
        await self.advance(run_id)

    async def _watch_heartbeat(self, run_id: str, node_id: str, hb_id: str) -> None:
        """After a restart the runner task is gone; poll the row until the
        heartbeat finishes or the watchdog fails it."""
        while True:
            try:
                hb = await self.store.get_heartbeat(hb_id)
            except NotFound:
                hb = {"id": hb_id, "status": "failed", "error": "heartbeat row vanished"}
            if hb["status"] != "running":
                await self._heartbeat_done(run_id, node_id, hb)
                return
            await asyncio.sleep(self.retry_s)

    async def _heartbeat_done(self, run_id: str, node_id: str, hb: dict) -> None:
        async with self._lock(run_id):
            run = await self.store.get_run(run_id)
            if run["status"] not in ACTIVE:
                return
            st = run["node_states"].get(node_id) or {}
            if st.get("status") != "running" or st.get("heartbeat_id") != hb["id"]:
                return  # stale callback (cancelled, or re-attached elsewhere)
            results = run["results"]
            out: dict[str, Any] = {
                "heartbeat_id": hb["id"],
                "status": hb["status"],
                "result": hb.get("result"),
                "json": _json_maybe(hb.get("result")),
                "proposed": hb.get("proposed") or [],
            }
            if hb.get("proposed"):
                plan = await self.store.create_plan(
                    {
                        "id": uuid.uuid4().hex,
                        "run_id": run_id,
                        "node_id": node_id,
                        "heartbeat_id": hb["id"],
                        "agent": hb["agent"],
                        "version": hb["version"],
                        "spec_sha256": hb["spec_sha256"],
                        "proposed": hb["proposed"],
                        "result": hb.get("result"),
                        "authored_by": hb.get("invoked_by", ""),
                    }
                )
                out["plan_id"] = plan["id"]
                st["plan_id"] = plan["id"]
            results[node_id] = out
            if hb["status"] == "done":
                self._finish(st, None, "done")
            else:
                self._finish(st, hb.get("error") or hb["status"], "failed")
            await self.store.save_run(
                run_id, status=run["status"], node_states=run["node_states"], results=results
            )
        await self.advance(run_id)

    async def _approval_expired(self, ap: dict) -> None:
        async with self._lock(ap["run_id"]):
            try:
                run = await self.store.get_run(ap["run_id"])
            except NotFound:
                return
            if run["status"] not in ACTIVE:
                return
            st = run["node_states"].get(ap["node_id"]) or {}
            if st.get("approval_id") != ap["id"]:
                return
            self._finish(st, "approval timed out", "failed")
            saved = await self.store.save_run(
                run["id"],
                status="failed",
                node_states=run["node_states"],
                results=run["results"],
                error=f"node '{ap['node_id']}': approval timed out",
            )
            self.alerts.emit("run.failed", self._run_payload(saved))

    async def _cancel_locked(self, run: dict) -> dict:
        states = run["node_states"]
        for st in states.values():
            if st.get("status") == "running" and st.get("heartbeat_id"):
                try:
                    await self.store.request_cancel(st["heartbeat_id"])
                except (Conflict, NotFound):
                    pass
            if st.get("status") == "running" and st.get("platform_run"):
                await self._stop_platform_run(run, st)
            if st.get("status") == "pending" or st.get("status") in _IN_FLIGHT:
                self._finish(st, None, "cancelled")
        await self.store.close_pending_approvals(run["id"], "cancelled")
        return await self.store.save_run(
            run["id"],
            status="cancelled",
            node_states=states,
            results=run["results"],
            error="cancelled by request",
        )

    # -- run nodes (ADR-0020) ------------------------------------------------------------

    def _freeze_run_requests(
        self, run: dict, spec: WorkflowSpec, gate: Node, states: dict, results: dict
    ) -> list[dict]:
        """Render the request of every pending ``run`` node downstream of
        ``gate``, now, and pin it on the node: what the human sees in the
        inbox is what will be sent, whatever later nodes produce. A reference
        to a node that has not finished cannot be shown, so it is an error the
        node fails with instead of a blank the platform would fill in. The
        walk stops at the next approval node: what lies below that one is
        shown, and frozen, when that gate is requested."""
        out_edges: dict[str, list[str]] = {}
        for e in spec.edges:
            if e.to != END:
                out_edges.setdefault(e.from_, []).append(e.to)
        approvals = {n.id for n in spec.nodes if n.type == "approval"}
        below: set[str] = set()
        queue = [gate.id]
        while queue:
            for nxt in out_edges.get(queue.pop(), []):
                if nxt not in below:
                    below.add(nxt)
                    if nxt not in approvals:
                        queue.append(nxt)
        ctx = {"inputs": run["inputs"], **results}
        frozen: list[dict] = []
        for n in spec.nodes:
            if n.type != "run" or n.id not in below:
                continue
            st = states.setdefault(n.id, {"status": "pending"})
            if st.get("status") != "pending":
                continue
            rendered = render(n.request, ctx)
            late = sorted(
                r
                for r in runs.ref_roots(n.request)
                if r != "inputs" and states.get(r, {}).get("status") != "done"
            )
            problems = [
                f"'{r}' had not finished when gate '{gate.id}' was requested" for r in late
            ] or runs.value_problems(n.kind, rendered)
            st["approved_request"] = rendered
            st["approved_gate"] = gate.id
            entry: dict[str, Any] = {"node": n.id, "kind": n.kind, "request": rendered}
            if problems:
                st["request_error"] = "; ".join(problems)
                entry["error"] = st["request_error"]
            else:
                st.pop("request_error", None)
            frozen.append(entry)
        return frozen

    async def _start_run_node(
        self, run: dict, spec: WorkflowSpec, node: Node, st: dict, states: dict, results: dict
    ) -> None:
        assert node.kind is not None
        if (await self.store.paused())["paused"]:
            self._finish(st, "agents are paused", "failed")
            return
        if not self._approved_on_path(node.id, spec, states, results):
            self._finish(
                st,
                "a run node starts only below an approved gate, and none is on the "
                "executed path to it (ADR-0020)",
                "failed",
            )
            return
        gate = st.get("approved_gate")
        if not gate or (results.get(gate) or {}).get("decision") != "approved":
            self._finish(
                st,
                f"the gate that last showed this request ('{gate or 'none'}') was not approved",
                "failed",
            )
            return
        request = st.get("approved_request")
        problems = (
            [st["request_error"]]
            if st.get("request_error")
            else runs.value_problems(node.kind, request)
        )
        if problems:
            self._finish(st, "request refused: " + "; ".join(problems), "failed")
            return
        acting = self._acting_principal(run, node.id, spec, states, results)
        st["acting"] = {
            "sub": acting.get("sub"),
            "roles": list(acting.get("roles") or []),
            **({"dev": True} if acting.get("dev") else {}),
        }
        # durable before the POST: a crash from here on is "outcome unknown",
        # which reconcile fails instead of starting the run a second time
        st["status"] = "starting"
        await self.store.save_run(
            run["id"], status=self._run_status(states)[0], node_states=states, results=results
        )
        backend = self.tool_backend(run, st["acting"])
        start = backend.start_run if node.kind == "scenario_run" else backend.start_load_run
        body = dict(request)
        res = await asyncio.get_running_loop().run_in_executor(None, lambda: start(body))
        platform_id = res.get("run_id") if isinstance(res, dict) else None
        if not platform_id:
            self._finish(st, f"the platform returned no run id: {str(res)[:200]}", "failed")
            return
        platform_id = str(platform_id)
        st["platform_run"] = {"kind": node.kind, "id": platform_id}
        st["deadline"] = time.time() + (node.timeout_s or runs.DEFAULT_TIMEOUT_S)
        st["status"] = "running"
        try:
            await self.store.add_platform_run(platform_id, node.kind, run["id"], node.id)
        except Exception:  # noqa: BLE001 - the node state already names the run
            log.exception("run %s node %s: platform run not recorded", run["id"], node.id)
        # the watcher reads the row: the run id must be on it before it looks
        await self.store.save_run(
            run["id"], status=self._run_status(states)[0], node_states=states, results=results
        )
        self._spawn(self._watch_platform_run(run["id"], node.id))

    async def _watch_platform_run(self, run_id: str, node_id: str) -> None:
        """Poll the platform until the run a ``run`` node started is over, or
        its deadline passes. Reads everything from the row, so the same loop
        serves a fresh start and a re-attach after a restart. An unreachable
        orchestrator is waited out (it restarts); a 404 is final."""
        while True:
            try:
                run = await self.store.get_run(run_id)
            except NotFound:
                return
            st = run["node_states"].get(node_id) or {}
            pr = st.get("platform_run") or {}
            if run["status"] not in ACTIVE or st.get("status") != "running" or not pr.get("id"):
                return
            if time.time() >= float(st.get("deadline") or 0):
                await self._platform_run_over(
                    run_id, node_id, pr["id"], None, "timed out waiting for the platform run"
                )
                return
            try:
                backend = self.tool_backend(run, st.get("acting"))
                get = backend.get_run if pr.get("kind") == "scenario_run" else backend.get_load_run
                rid = pr["id"]
                detail = await asyncio.get_running_loop().run_in_executor(None, lambda: get(rid))
            except Exception as exc:  # noqa: BLE001 - waited out until the deadline
                log.warning("run %s node %s: poll failed: %s", run_id, node_id, exc)
            else:
                if detail is None:
                    await self._platform_run_over(
                        run_id, node_id, pr["id"], None, "the platform run no longer exists (404)"
                    )
                    return
                if runs.finished(detail):
                    await self._platform_run_over(run_id, node_id, pr["id"], detail, None)
                    return
            await asyncio.sleep(self.retry_s)

    async def _platform_run_over(
        self, run_id: str, node_id: str, platform_id: str, detail: dict | None, error: str | None
    ) -> None:
        async with self._lock(run_id):
            run = await self.store.get_run(run_id)
            if run["status"] not in ACTIVE:
                return
            st = run["node_states"].get(node_id) or {}
            pr = st.get("platform_run") or {}
            if st.get("status") != "running" or pr.get("id") != platform_id:
                return  # cancelled, or already finished by another watcher
            if error is None and detail is not None:
                res = runs.verdict(pr["kind"], platform_id, detail)
                # a live load run's answer names neither: the approved request does
                asked = st.get("approved_request") or {}
                res["environment"] = res["environment"] or asked.get("environment_name")
                res["label"] = res["label"] or asked.get("label")
                run["results"][node_id] = res
                self._finish(st, None, "done")
            else:
                if "timed out" in (error or ""):
                    await self._stop_platform_run(run, st)
                self._finish(st, error or "platform run failed", "failed")
            await self.store.save_run(
                run_id, status=run["status"], node_states=run["node_states"], results=run["results"]
            )
        await self.advance(run_id)

    async def _stop_platform_run(self, run: dict, st: dict) -> None:
        """Stop the platform run this node started (stop-ownership: the engine
        never touches a run it did not start). Best effort, recorded."""
        pr = st.get("platform_run") or {}
        if not pr.get("id"):
            return
        try:
            backend = self.tool_backend(run, st.get("acting"))
            stop = backend.cancel_run if pr.get("kind") == "scenario_run" else backend.stop_load_run
            rid = pr["id"]
            await asyncio.get_running_loop().run_in_executor(None, lambda: stop(rid))
            st["platform_run_stopped"] = True
        except Exception as exc:  # noqa: BLE001 - a stop that fails is data on the row
            log.warning("run %s: stopping platform run %s failed: %s", run["id"], pr["id"], exc)
            st["platform_run_stop_error"] = f"{type(exc).__name__}: {exc}"[:300]

    def _acting_principal(
        self, run: dict, node_id: str, spec: WorkflowSpec, states: dict, results: dict
    ) -> dict:
        """Who a node acts as downstream: the user who started the run, or,
        when no human did (a trigger, a service token), the human who approved
        the nearest gate on the executed path. With neither, the run's own
        role-less principal: it reads, and ordinary RBAC refuses the rest."""
        p = run.get("principal") or {}
        if not p.get("trigger") and (p.get("dev") or p.get("roles")):
            return p
        return self._approver_on_path(node_id, spec, states, results) or p

    def _approver_on_path(
        self, node_id: str, spec: WorkflowSpec, states: dict, results: dict
    ) -> dict | None:
        by_id = {n.id: n for n in spec.nodes}
        preds: dict[str, list[Edge]] = {n.id: [] for n in spec.nodes}
        for e in spec.edges:
            if e.to != END and e.from_ in preds and e.to in preds:
                preds[e.to].append(e)
        best: dict | None = None
        seen: set[str] = set()
        stack = [node_id]
        while stack:
            for e in preds.get(stack.pop(), []):
                if states.get(e.from_, {}).get("status") != "done" or not self._edge_fires(
                    e, by_id[e.from_], results
                ):
                    continue
                res = results.get(e.from_) or {}
                if by_id[e.from_].type == "approval" and res.get("decision") == "approved":
                    # the nearest gate on this path; the newest decision wins
                    if best is None or str(res.get("at") or "") > str(best.get("at") or ""):
                        best = res
                    continue
                if e.from_ not in seen:
                    seen.add(e.from_)
                    stack.append(e.from_)
        if best is None or not best.get("by"):
            return None
        return {
            "sub": best["by"],
            "roles": list(best.get("roles") or []),
            **({"dev": True} if best.get("dev") else {}),
        }

    # -- helpers -----------------------------------------------------------------------

    async def _spec(self, run: dict) -> WorkflowSpec:
        ver = await self.store.get_version("workflow", run["workflow"], run["version"])
        return WorkflowSpec.model_validate(ver["spec"])

    @staticmethod
    def _finish(st: dict | None, error: str | None, status: str) -> None:
        if st is None:
            return
        st["status"] = status
        st["finished_at"] = _now()
        if error:
            st["error"] = error

    @staticmethod
    def _run_payload(run: dict) -> dict:
        return {
            "run_id": run["id"],
            "workflow": run["workflow"],
            "version": run["version"],
            "status": run["status"],
            "error": run.get("error"),
            "invoked_by": run.get("invoked_by"),
            "started_at": run.get("started_at"),
            "finished_at": run.get("finished_at"),
        }

    def _lock(self, run_id: str) -> asyncio.Lock:
        lock = self._locks.get(run_id)
        if lock is None:
            lock = self._locks[run_id] = asyncio.Lock()
        return lock

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


__all__ = ["ACTIVE", "TERMINAL", "Engine"]
