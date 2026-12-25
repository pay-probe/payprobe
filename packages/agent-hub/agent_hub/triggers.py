"""Wake sources other than a human (ADR-0010 phase 4): platform events and
schedules.

* **Events.** The orchestrator POSTs run-lifecycle events (``run.completed``,
  ``run.failed``, ``gate.failed``) to ``/events`` with its service token.
  Every active agent whose spec declares an ``event`` trigger with that name
  gets one heartbeat, ``wake="event"``, with the event as its input. The
  principal is the event itself (``sub = "event:<name>"``, no roles): an
  advisor reads fine under it; a write from an event-woken plan/full agent is
  refused downstream by ordinary RBAC, which is the intended fence until a
  workflow with an approval carries a human's authority.
* **Schedules.** A slow tick (the same 30 s cadence as the engine) wakes agents
  whose ``schedule`` trigger is due: ``interval_sec`` since the last scheduled
  wake, or ``daily_at`` (HH:MM UTC) once the wall clock passes it and no
  scheduled wake happened after it today. Nothing is scheduled while agents
  are paused, so a pause never fills the heartbeat log with refusals.

Both go through the one heartbeat code path (``launch_heartbeat``): limits,
budget, coalescing and alerts apply unchanged.

**Workflows (ADR-0020).** A workflow's own ``triggers`` start a *run* of it on
the same two sources, through the engine's one ``start``. The run's principal
is role-less (``scheduler`` / ``event:<name>``) and carries a ``trigger``
label, so it reads, and anything that writes or starts traffic waits at an
approval for a human. Four fences keep an unattended source from piling up
work: nothing while paused; no second active run with the same trigger and
the same inputs (``duplicate``); at most ``max_active`` triggered runs of one
workflow (``max_active``); and an event about a platform run that a workflow
itself started triggers no workflow (``own_run``), so a workflow cannot loop
on its own runs.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from .exprs import render
from .models import AgentSpec, WorkflowSpec, WorkflowTrigger
from .store import RegistryStore

log = logging.getLogger(__name__)

HeartbeatLauncher = Callable[..., Awaitable[dict]]
#: the engine's ``start`` (creates a run and advances it)
WorkflowStarter = Callable[..., Awaitable[dict]]


def agents_for_event(
    specs: list[tuple[str, int, dict]], event: str
) -> list[tuple[str, int, AgentSpec]]:
    """Active agents declaring an ``event`` trigger named ``event``. Pure."""
    out: list[tuple[str, int, AgentSpec]] = []
    for name, version, raw in specs:
        spec = AgentSpec.model_validate(raw)
        if any(t.kind == "event" and t.event == event for t in spec.triggers):
            out.append((name, version, spec))
    return out


def trigger_due(t: Any, last: datetime | None, now: datetime) -> bool:
    """Is one ``schedule`` trigger due, given the last start it caused? Pure.
    Works for an agent's ``Trigger`` and a workflow's ``WorkflowTrigger``."""
    if t.kind != "schedule":
        return False
    if t.interval_sec and (last is None or (now - last).total_seconds() >= t.interval_sec):
        return True
    if t.daily_at:
        hh, mm = (int(x) for x in t.daily_at.split(":"))
        due_at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if now >= due_at and (last is None or last < due_at):
            return True
    return False


def schedule_due(spec: AgentSpec, last: datetime | None, now: datetime) -> bool:
    """Is any ``schedule`` trigger of ``spec`` due, given the last scheduled wake? Pure."""
    return any(trigger_due(t, last, now) for t in spec.triggers)


class WakeSources:
    def __init__(
        self,
        store: RegistryStore,
        launch: HeartbeatLauncher,
        start_workflow: WorkflowStarter | None = None,
    ) -> None:
        self.store = store
        self.launch = launch
        self.start_workflow = start_workflow
        self._ticker: asyncio.Task | None = None
        self.scheduled = 0
        self.evented = 0
        #: workflow runs started by a trigger, and skips by reason (ADR-0020)
        self.workflows_started = 0
        self.workflows_skipped: dict[str, int] = {}
        # one decision at a time: the duplicate / max_active checks read the
        # runs table and must not interleave with another trigger's start
        self._wf_lock = asyncio.Lock()

    # -- events --------------------------------------------------------------------------

    async def on_event(self, event: str, payload: dict) -> list[dict]:
        """Wake every agent triggered by ``event``; returns one row per agent."""
        woken: list[dict] = []
        for name, version, spec in agents_for_event(await self.store.active_specs("agent"), event):
            try:
                ver = await self.store.get_version("agent", name, version)
                row = await self.launch(
                    name=name,
                    version=version,
                    spec=spec,
                    spec_sha256=ver["spec_sha256"],
                    caller={"sub": f"event:{event}", "roles": []},
                    input_text=json.dumps(payload, indent=2, default=str),
                    wake="event",
                )
            except Exception as exc:  # noqa: BLE001 - one agent's launch never starves the rest
                log.warning("event %s: wake of %s@%s failed: %s", event, name, version, exc)
                woken.append(
                    {"agent": name, "version": version, "status": "error", "error": str(exc)}
                )
                continue
            self.evented += 1
            woken.append(self._row(name, version, row))
        return woken

    # -- schedules -----------------------------------------------------------------------

    async def tick_schedules(self, now: datetime | None = None) -> list[dict]:
        if (await self.store.paused())["paused"]:
            return []
        now = now or datetime.now(UTC)
        woken: list[dict] = []
        for name, version, raw in await self.store.active_specs("agent"):
            spec = AgentSpec.model_validate(raw)
            if not any(t.kind == "schedule" for t in spec.triggers):
                continue
            last = await self.store.last_wake_at(name, "schedule")
            if not schedule_due(spec, last, now):
                continue
            try:
                ver = await self.store.get_version("agent", name, version)
                row = await self.launch(
                    name=name,
                    version=version,
                    spec=spec,
                    spec_sha256=ver["spec_sha256"],
                    caller={"sub": "scheduler", "roles": []},
                    input_text=json.dumps({"wake": "schedule", "at": now.isoformat()}),
                    wake="schedule",
                )
            except Exception as exc:  # noqa: BLE001 - one agent's launch never starves the rest
                log.warning("schedule: wake of %s@%s failed: %s", name, version, exc)
                woken.append(
                    {"agent": name, "version": version, "status": "error", "error": str(exc)}
                )
                continue
            self.scheduled += 1
            woken.append(self._row(name, version, row))
        return woken

    # -- workflows (ADR-0020) ------------------------------------------------------------

    async def _triggered_workflows(self, kind: str):
        """Every (name, version, spec, index, trigger) of ``kind`` among the
        active workflows. A stored spec this build cannot read is skipped."""
        for name, version, raw in await self.store.active_specs("workflow"):
            try:
                spec = WorkflowSpec.model_validate(raw)
            except Exception as exc:  # noqa: BLE001 - one bad spec never starves the rest
                log.warning("workflow %s@%s: unreadable spec: %s", name, version, exc)
                continue
            for i, trig in enumerate(spec.triggers):
                if trig.kind == kind:
                    yield name, version, spec, i, trig

    def _skip(self, name: str, version: int, reason: str) -> dict:
        self.workflows_skipped[reason] = self.workflows_skipped.get(reason, 0) + 1
        log.debug("workflow %s@%s: trigger skipped (%s)", name, version, reason)
        return {"workflow": name, "version": version, "status": "skipped", "skipped": reason}

    async def _trigger(
        self,
        name: str,
        version: int,
        spec: WorkflowSpec,
        trig: WorkflowTrigger,
        sub: str,
        label: str,
        inputs: dict,
    ) -> dict:
        assert self.start_workflow is not None
        async with self._wf_lock:
            if (await self.store.paused())["paused"]:
                return self._skip(name, version, "paused")
            active = await self.store.active_triggered_runs(name)
            if any(a["trigger"] == label and a["inputs"] == inputs for a in active):
                return self._skip(name, version, "duplicate")
            if len(active) >= trig.max_active:
                return self._skip(name, version, "max_active")
            try:
                ver = await self.store.get_version("workflow", name, version)
                run = await self.start_workflow(
                    name,
                    version,
                    spec,
                    ver["spec_sha256"],
                    inputs=inputs,
                    # role-less: reads only, until a human approves a gate in the run
                    caller={"sub": sub, "roles": []},
                    trigger=label,
                )
            except Exception as exc:  # noqa: BLE001 - one workflow's start never starves the rest
                log.warning("workflow %s@%s: triggered start failed: %s", name, version, exc)
                return {"workflow": name, "version": version, "status": "error", "error": str(exc)}
        self.workflows_started += 1
        return {
            "workflow": name,
            "version": version,
            "status": run["status"],
            "run_id": run["id"],
            "trigger": label,
        }

    async def on_event_workflows(self, event: str, payload: dict) -> list[dict]:
        """Start every workflow with an ``event`` trigger named ``event``; one
        row per trigger (started, skipped with a reason, or error)."""
        if self.start_workflow is None:
            return []
        out: list[dict] = []
        own: bool | None = None
        async for name, version, spec, _i, trig in self._triggered_workflows("event"):
            if trig.event != event:
                continue
            if own is None:
                rid = payload.get("run_id")
                own = bool(isinstance(rid, str) and rid and await self.store.is_platform_run(rid))
            if own:
                # the run this event is about was started by a workflow: no loop
                out.append(self._skip(name, version, "own_run"))
                continue
            inputs = render(trig.inputs, {"event": payload})
            label = f"event:{event}"
            out.append(await self._trigger(name, version, spec, trig, label, label, inputs))
        return out

    async def tick_workflow_schedules(self, now: datetime | None = None) -> list[dict]:
        if self.start_workflow is None or (await self.store.paused())["paused"]:
            return []
        now = now or datetime.now(UTC)
        out: list[dict] = []
        async for name, version, spec, i, trig in self._triggered_workflows("schedule"):
            label = f"schedule:{i}"
            if not trigger_due(trig, await self.store.last_triggered_at(name, label), now):
                continue
            out.append(
                await self._trigger(name, version, spec, trig, "scheduler", label, trig.inputs)
            )
        return out

    def start_ticker(self, interval_s: float = 30.0) -> None:
        if self._ticker is None:
            self._ticker = asyncio.create_task(self._tick_forever(interval_s))

    async def _tick_forever(self, interval_s: float) -> None:
        while True:
            await asyncio.sleep(interval_s)
            try:
                await self.tick_schedules()
            except Exception:  # noqa: BLE001 - a tick must never kill the ticker
                log.exception("schedule tick failed")
            try:
                await self.tick_workflow_schedules()
            except Exception:  # noqa: BLE001 - a tick must never kill the ticker
                log.exception("workflow schedule tick failed")

    def stop(self) -> None:
        if self._ticker:
            self._ticker.cancel()
            self._ticker = None

    @staticmethod
    def _row(name: str, version: int, row: dict) -> dict:
        return {
            "agent": name,
            "version": version,
            "heartbeat_id": row.get("id"),
            "status": row.get("status"),
            "coalesced": bool(row.get("coalesced")),
        }

    def stats(self) -> dict[str, Any]:
        return {
            "evented": self.evented,
            "scheduled": self.scheduled,
            "workflows_started": self.workflows_started,
            "workflows_skipped": dict(self.workflows_skipped),
        }


__all__ = ["WakeSources", "agents_for_event", "schedule_due", "trigger_due"]
