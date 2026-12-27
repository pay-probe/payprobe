"""WorkerEngine — the three-phase test execution core.

Phase model (spec §6.3 / §9):
  Phase 1  Components   health_check() on every adapter the run dispatches to
                        (its scenarios, their call sub-scenarios and its
                        fixtures); environment adapters it never uses are
                        neither dialled nor checked.
  Phase 2  Integration  run ``component`` + ``integration`` scenarios.
  Phase 3  End-to-End   run ``e2e`` scenarios, diffed against baseline downstream.

Blast-radius gating: a scenario is BLOCKED (not failed) when it depends on a
target that failed an earlier gate. Phase 1 failures block any scenario touching
the unhealthy target; phase 2 failures block e2e scenarios touching a target
whose integration scenario failed.

Concurrency: two semaphores cap the envelope — total outbound connections and
simultaneously executing steps — matching the spec's 50K/10K ceilings, sized
per-run from the environment's connection budget.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable

from payprobe_common import security_scope
from payprobe_common.security_scope import STEP_KINDS

from ..adapters.base.base_adapter import StepResult
from ..adapters.registry import AdapterRegistry
from .events import (
    PHASE_UPDATE,
    RUN_COMPLETED,
    RUN_STARTED,
    SCENARIO_RESULT,
    EventSink,
    FanoutSink,
    NullSink,
    QueueSink,
    RunEvent,
)
from .runner import (
    BLOCKED,
    FAILED,
    PASSED,
    ScenarioResult,
    ScenarioRunner,
    batch_targets,
    scenario_targets,
)

log = logging.getLogger(__name__)

# scenario test_class -> phase bucket
PHASE_2_CLASSES = {"component", "integration"}
PHASE_3_CLASSES = {"e2e"}


def _step_kinds(scenario: dict) -> set[str]:
    """Every node kind a scenario can run, its sub-scenarios included."""
    kinds = {str(s.get("kind", "action")) for s in scenario.get("steps", []) if isinstance(s, dict)}
    for sub in (scenario.get("subflows") or {}).values():
        if isinstance(sub, dict):
            kinds |= {
                str(s.get("kind", "action")) for s in sub.get("steps", []) if isinstance(s, dict)
            }
    return kinds


class WorkerEngine:
    def __init__(
        self,
        env_config: dict,
        sink: EventSink | None = None,
        *,
        max_connections: int | None = None,
        max_ops: int | None = None,
    ) -> None:
        self.env_config = env_config
        self.sink = sink or NullSink()
        self.registry = AdapterRegistry(env_config)

        budget = env_config.get("connection_budget", {})
        conn = max_connections or budget.get("total", 50_000)
        ops = max_ops or min(conn, 10_000)
        self.connection_semaphore = asyncio.Semaphore(conn)
        self.ops_limiter = asyncio.Semaphore(ops)
        #: pause before the one phase-1 retry of unhealthy components — long
        #: enough for a relay's stale-upstream reconnect, short enough not to
        #: drag every genuinely-dead-target run (tests set it to 0).
        self.phase1_retry_delay_sec: float = float(env_config.get("phase1_retry_delay_sec", 1.0))

    # -- lifecycle -----------------------------------------------------------

    async def warmup_adapters(self, targets: Iterable[str] | None = None) -> None:
        """Connect adapters ahead of use: only ``targets`` when given, else
        every adapter the environment declares (see ``AdapterRegistry.warmup``)."""
        await self.registry.warmup(targets)

    async def teardown(self) -> None:
        await self.registry.disconnect_all()

    # -- streaming API -------------------------------------------------------

    async def iter_run(self, scenarios: list[dict], run_id: str):
        """Run a batch and yield each event live as it happens.

        ``async for event in engine.iter_run(scenarios, run_id): ...``

        The base sink (Redis stream, etc.) still receives every event; this
        adds a private in-memory queue fanned out alongside it. The loop ends
        after the terminal ``run.completed`` event.
        """
        queue = QueueSink()
        base = self.sink
        self.sink = FanoutSink([base, queue])
        task = asyncio.create_task(self.run_scenario_batch(scenarios, run_id))
        try:
            async for event in queue.drain():
                yield event
            await task
        finally:
            self.sink = base
            if not task.done():
                task.cancel()

    # -- step execution (owns the concurrency envelope) ----------------------

    async def _execute_step(
        self,
        target: str,
        action: str,
        payload: dict,
        assertions: list,
    ) -> StepResult:
        async with self.connection_semaphore, self.ops_limiter:
            # a security run: everything this step starts carries the marker
            with security_scope.active(self.registry.security_scope):
                adapter = await self.registry.get(target)
                start = time.monotonic()
                sr = await adapter.execute(action, payload)
            if not sr.duration_ms:
                sr.duration_ms = int((time.monotonic() - start) * 1000)
            if assertions:
                # the step's measured timing is an assertable metric
                # (spec §10 tracks duration_ms per step); expose it
                # alongside the response without clobbering a real field.
                target_obj = dict(sr.response_payload or {})
                target_obj.setdefault("duration_ms", sr.duration_ms)
                sr.assertions = adapter.assert_response(target_obj, assertions)
            return sr

    # -- the run -------------------------------------------------------------

    async def run_scenario_batch(
        self,
        scenarios: list[dict],
        run_id: str,
        debug_hook=None,
        fixtures: dict | None = None,
    ) -> dict:
        """Execute a batch of scenarios through the three-phase pipeline.

        A security run (ADR-0021) is the same pipeline inside its scope: the
        whole batch runs under the marker, a step kind outside the list stops
        the run before anything connects, and the summary says how many
        requests were sent and why the run stopped, if it did."""
        scope = self.registry.security_scope
        if scope is None:
            return await self._run_scenario_batch(scenarios, run_id, debug_hook, fixtures)
        every = [*scenarios, *((fixtures or {}).get("before") or [])]
        every += (fixtures or {}).get("after") or []
        bad = sorted({k for sc in every for k in _step_kinds(sc)} - STEP_KINDS)
        if scope.tripped is None and scope.run_id != run_id:
            # a scope is signed for one run: it does not carry over to another
            scope.trip("not_allowed", "this scope was signed for another run. Nothing was sent")
        if bad and scope.tripped is None:
            scope.trip(
                "not_allowed",
                f"step kind {', '.join(bad)} cannot run inside a security run. " "Nothing was sent",
            )
        with security_scope.active(scope):
            summary = await self._run_scenario_batch(scenarios, run_id, debug_hook, fixtures)
        stopped = scope.tripped
        summary["security"] = {
            "record_id": scope.record_id,
            "requests": scope.sent,
            "stopped": {"reason": stopped[0], "message": stopped[1]} if stopped else None,
        }
        if stopped:
            summary["status"] = FAILED
        return summary

    async def _run_scenario_batch(
        self,
        scenarios: list[dict],
        run_id: str,
        debug_hook=None,
        fixtures: dict | None = None,
    ) -> dict:
        """The three-phase pipeline of :meth:`run_scenario_batch`.

        ``debug_hook`` (if given) is an async ``(node_id, context)`` callback the
        runner awaits before each node — the orchestrator uses it for
        breakpoints / step-through.

        ``fixtures`` (ADR-0012) is ``{"before": [scenario, …], "after": [scenario, …]}``:
        ordinary scenarios run once around the whole run. ``before`` fixtures run
        sequentially after phase 1 and a failure BLOCKs every scenario (phase 1
        semantics, the run is FAILED); ``after`` fixtures run sequentially after
        phase 3 in a ``finally`` — also on cancel or error — and can only
        annotate, never flip a verdict. Their results land under
        ``summary["fixtures"]`` and take no part in scenario counts or gates.

        Returns a run summary dict suitable for persistence / reporting.
        """
        secrets = sorted({s for sc in scenarios for s in (sc.get("__secrets__") or [])})
        runner = ScenarioRunner(self.sink, run_id, debug_hook, secrets)
        runner.security_scope = self.registry.security_scope
        await self.sink.publish(
            RunEvent(
                RUN_STARTED,
                run_id,
                {
                    "scenario_count": len(scenarios),
                },
            )
        )

        phase2 = [s for s in scenarios if s.get("test_class", "e2e") in PHASE_2_CLASSES]
        phase3 = [s for s in scenarios if s.get("test_class", "e2e") in PHASE_3_CLASSES]

        summary: dict = {"run_id": run_id, "phases": {}, "scenarios": []}

        # ---- Phase 1: component health checks ----
        # Only the targets this run can dispatch to (its scenarios, their call
        # sub-scenarios, its fixtures). An environment may declare adapters the
        # run never uses; probing those would fail a run whose every case
        # passed (2026-11-13: two unused, unreachable TCP adapters failed a
        # one-step preview that ran green against its own connection).
        fixtures = fixtures or {}
        before = list(fixtures.get("before") or [])
        after = list(fixtures.get("after") or [])
        await self.warmup_adapters(batch_targets([*scenarios, *before, *after]))
        health = await self.registry.health_check_all()
        failed_targets = {t for t, ok in health.items() if not ok}
        recovered: list[str] = []
        if failed_targets:
            # Second chance before blocking the run: a relay/proxy with a
            # stale upstream heals itself on the first attempt (its reconnect
            # can outlive the probe's timeout), so one re-probe after a beat
            # turns a transient warmup fault into a passing phase 1.
            await asyncio.sleep(self.phase1_retry_delay_sec)
            retried = await self.registry.retry_unhealthy(failed_targets)
            recovered = sorted(t for t, ok in retried.items() if ok)
            failed_targets -= set(recovered)
        phase1_status = PASSED if not failed_targets else FAILED
        summary["phases"]["phase_1"] = {
            "status": phase1_status,
            "components": len(health),
            "failed": sorted(failed_targets),
        }
        if recovered:
            # surfaced in the report so a flaky component is visible even
            # when the retry saved the run
            summary["phases"]["phase_1"]["recovered"] = recovered
        # ---- Fixtures (before): once, after phase 1, before any scenario ----
        if before or after:
            summary["fixtures"] = {}
        if before:
            if phase1_status == PASSED:
                b_results = await self._run_fixtures(runner, before, phase=1, kind="before")
                summary["fixtures"]["before"] = [self._scenario_dict(r) for r in b_results]
                if any(r.status != PASSED for r in b_results):
                    # a failed before-fixture blocks the run exactly like a failed
                    # component: every scenario is BLOCKED and the run is FAILED
                    phase1_status = FAILED
                    summary["phases"]["phase_1"]["status"] = FAILED
                    summary["phases"]["phase_1"]["fixture_failed"] = [
                        r.scenario_id for r in b_results if r.status != PASSED
                    ]
                    failed_targets = failed_targets | {
                        t for sc in scenarios for t in scenario_targets(sc)
                    }
            else:
                summary["fixtures"]["before"] = []  # not run: phase 1 already failed
        await self._emit_phase(run_id, 1, phase1_status, summary["phases"]["phase_1"])

        try:
            p2_results, p3_results = await self._run_phases_2_and_3(
                runner, phase2, phase3, run_id, failed_targets, summary
            )
        finally:
            # ---- Fixtures (after): once, whatever happened (pass, fail, cancel) ----
            if after:
                a_results = await self._run_fixtures(runner, after, phase=3, kind="after")
                summary["fixtures"]["after"] = [self._scenario_dict(r) for r in a_results]

        for r in (*p2_results, *p3_results):
            summary["scenarios"].append(self._scenario_dict(r))

        statuses = {s["status"] for s in summary["scenarios"]}
        summary["status"] = (
            FAILED
            if FAILED in statuses or phase1_status == FAILED
            else (PASSED if statuses <= {PASSED, BLOCKED} else FAILED)
        )
        await self.sink.publish(
            RunEvent(
                RUN_COMPLETED,
                run_id,
                {
                    "status": summary["status"],
                    "phases": summary["phases"],
                },
            )
        )
        await self.teardown()
        return summary

    async def _run_phases_2_and_3(
        self,
        runner: ScenarioRunner,
        phase2: list[dict],
        phase3: list[dict],
        run_id: str,
        failed_targets: set[str],
        summary: dict,
    ) -> tuple[list[ScenarioResult], list[ScenarioResult]]:
        # ---- Phase 2: integration / component scenarios ----
        p2_results, p2_failed_targets = await self._run_phase(
            runner,
            phase2,
            phase=2,
            blocked_targets=failed_targets,
        )
        summary["phases"]["phase_2"] = self._phase_summary(p2_results)
        await self._emit_phase(
            run_id, 2, summary["phases"]["phase_2"]["status"], summary["phases"]["phase_2"]
        )

        # ---- Phase 3: end-to-end scenarios ----
        p3_blocked = failed_targets | p2_failed_targets
        p3_results, _ = await self._run_phase(
            runner,
            phase3,
            phase=3,
            blocked_targets=p3_blocked,
        )
        summary["phases"]["phase_3"] = self._phase_summary(p3_results)
        await self._emit_phase(
            run_id, 3, summary["phases"]["phase_3"]["status"], summary["phases"]["phase_3"]
        )
        return p2_results, p3_results

    # -- helpers -------------------------------------------------------------

    async def _run_phase(
        self,
        runner: ScenarioRunner,
        scenarios: list[dict],
        *,
        phase: int,
        blocked_targets: set[str],
    ) -> tuple[list[ScenarioResult], set[str]]:
        results: list[ScenarioResult] = []
        newly_failed_targets: set[str] = set()
        runnable: list[dict] = []

        for sc in scenarios:
            if scenario_targets(sc) & blocked_targets:
                blocked = ScenarioResult(
                    scenario_id=sc.get("id", sc.get("name", "?")),
                    name=sc.get("name", "?"),
                    status=BLOCKED,
                )
                results.append(blocked)
                await self.sink.publish(
                    RunEvent(
                        SCENARIO_RESULT,
                        runner.run_id,
                        {
                            "scenario": blocked.scenario_id,
                            "phase": phase,
                            "status": BLOCKED,
                        },
                    )
                )
            else:
                runnable.append(sc)

        # run the unblocked scenarios concurrently — the semaphores cap actual
        # parallelism, so this scales without unbounded task explosion.
        coros = [runner.run(sc, self._execute_step, phase) for sc in runnable]
        for r in await asyncio.gather(*coros):
            results.append(r)
            if r.status == FAILED:
                newly_failed_targets |= {s.target for s in r.steps if s.status != PASSED}
            await self.sink.publish(
                RunEvent(
                    SCENARIO_RESULT,
                    runner.run_id,
                    {
                        "scenario": r.scenario_id,
                        "phase": phase,
                        "status": r.status,
                    },
                )
            )
        return results, newly_failed_targets

    @staticmethod
    def _scenario_dict(r: ScenarioResult) -> dict:
        out = {
            "scenario_id": r.scenario_id,
            "name": r.name,
            "status": r.status,
            "steps": [o.__dict__ for o in r.steps],
            "notes": list(getattr(r, "notes", []) or []),
            # ADR-0014: handled failures that did not fail the run, per
            # "<step>:<route>", so Go/No-Go can show them next to the verdict.
            "handled": dict(getattr(r, "handled", {}) or {}),
        }
        # ADR-0021 phase 2: the security check verdicts this scenario produced,
        # one per step that carried a ``check`` block. The orchestrator turns
        # them into findings when the run ends.
        checks = [o.security_check for o in r.steps if getattr(o, "security_check", None)]
        if checks:
            out["security_checks"] = checks
        return out

    async def _run_fixtures(
        self, runner: ScenarioRunner, scenarios: list[dict], *, phase: int, kind: str
    ) -> list[ScenarioResult]:
        """Run fixture scenarios one after another (they seed or verify shared
        state, so never concurrently). A fixture that raises is recorded as
        FAILED with the error, never propagated: a broken after-fixture must not
        hide the run's own verdict."""
        results: list[ScenarioResult] = []
        for sc in scenarios:
            try:
                r = await runner.run(sc, self._execute_step, phase)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — recorded, never raised
                r = ScenarioResult(
                    scenario_id=sc.get("id", sc.get("name", "?")),
                    name=sc.get("name", "?"),
                    status=FAILED,
                    notes=[f"fixture_error:{type(exc).__name__}: {exc}"],
                )
            results.append(r)
            await self.sink.publish(
                RunEvent(
                    SCENARIO_RESULT,
                    runner.run_id,
                    {
                        "scenario": r.scenario_id,
                        "phase": phase,
                        "status": r.status,
                        "fixture": kind,
                    },
                )
            )
        return results

    @staticmethod
    def _phase_summary(results: list[ScenarioResult]) -> dict:
        total = len(results)
        passed = sum(r.status == PASSED for r in results)
        failed = sum(r.status == FAILED for r in results)
        blocked = sum(r.status == BLOCKED for r in results)
        if failed:
            status = FAILED
        elif total and passed == total or total == 0:
            status = PASSED
        else:
            status = "partial"
        return {
            "status": status,
            "total": total,
            "passed": passed,
            "failed": failed,
            "blocked": blocked,
        }

    async def _emit_phase(self, run_id: str, phase: int, status: str, data: dict) -> None:
        await self.sink.publish(
            RunEvent(
                PHASE_UPDATE,
                run_id,
                {
                    "phase": phase,
                    "status": status,
                    **data,
                },
            )
        )
