# ADR-0020: Run nodes in the workflow engine, and workflow triggers

**Status:** Accepted (2026-12-24, on David's pick of "run nodes engine-only with workflow triggers", assessment items 61 and 62; phases 1 to 4 built 2026-12-24, merged to `main` 2026-12-25 as PR #24; a run against a live stack and the host click-through owed)
**Date:** 2026-12-24
**Deciders:** David (platform owner)

## Context

ADR-0010 built the workflow engine (`packages/agent-hub/agent_hub/engine.py`):
a persisted state machine over a JSON DAG with six node types (`agent_task`,
`tool`, `condition`, `approval`, `parallel`, `join`). State on 2026-12-24,
before this ADR:

1. **No workflow step can start a test and learn its verdict.** The toolkit's
   execute tier holds three tools: `train_insights`, `playground_execute` and
   `start_load_run`. Nothing starts a scenario run (`POST /runs`). A `tool`
   node calls `start_load_run` and finishes when the POST returns, so the
   workflow never sees the result. ADR-0010 says "a deterministic pipeline
   executes them; the agent re-enters between runs" (line 309). That pipeline
   was never built: `certification-plan` ends at "apply the approved config"
   and a human runs the tests.
2. **Events and schedules wake one agent, never a workflow.**
   `triggers.py` `agents_for_event` scans agent specs only. A workflow starts
   from `POST /workflows/{name}/run` (admin) or the MCP `run_workflow` tool.
3. **The tool registry is model-facing in three loops.** The agent-hub runner,
   the mounted assistant (`payprobe-assistant/assistant_service/loop.py:133`)
   and the scenario-service shim (`scenario-service/api/agent.py:79`) all build
   their tool list with `schemas_for(tiers)` and execute through `dispatch`.
   Anything added to `agent_toolkit.REGISTRY` is one tier check away from a
   model.
4. **ATLAS §6 draws a line: "The assistant configures; the operator runs.
   Don't give the model start/stop."** `start_load_run` is the one exception,
   capped at `AGENT_LOAD_APPROVAL_TPS` (100 tps) inside a heartbeat.
5. **Unattended runs already exist, configured by a human.** The orchestrator's
   `/schedules` launches a `CreateRunRequest` or a `LoadRunRequest` on an
   interval or at a time of day. The request is fixed by the person who created
   the schedule.
6. **The orchestrator checks no roles.** `orchestrator/api/auth.py` verifies the
   bearer and nothing else (assessment item 9, open). A token's `sub` is an
   audit attribution there, not an authorisation.
7. **Found while reading, not changed here:** a `tool` node labelled
   `environment: mock` is exempt from the approval gate, and the engine then
   refuses args that name another environment
   (`test_write_tool_node_labelled_mock_is_scoped_to_mock`). Args that name
   *no* environment pass, and the orchestrator then uses its default
   environment. Recorded as assessment item 68. *Fixed 2026-12-25:* the
   `mock` label no longer exempts a `tool` node (dated note in ADR-0010).

## Decision

1. **A new node type, `run`, executed by the engine.** It is not a toolkit
   tool and is not in `agent_toolkit.REGISTRY`. No agent allowlist, chat loop
   or plan can name it, and `plan-executor` cannot apply it. Fields:
   `kind` (`scenario_run` or `load_run`), `request` (an object, `${...}`
   templates allowed in values), `timeout_s` (60 s to 30 days, default 3600 s).
2. **A `run` node is always below a human approval.** Publishing refuses a
   `run` node unless every path to it crosses an approval's `approved` edge.
   The engine checks the same thing over the edges that fired. There is no
   `mock` exemption for `run` nodes.
3. **The human approves the exact request.** When an approval is requested,
   the engine renders the `request` of every `run` node downstream of it and
   stores the result on the approval (`context.runs`, shown in the inbox) and
   on the node (`approved_request`). The node later sends exactly that object.
   It is never rendered again. The walk stops at the next approval node: a
   `run` node below a second gate is shown and frozen at that gate, so its
   request may use results produced between the two. A reference to a node that has not finished
   when the gate is requested fails the `run` node with a message; publishing
   refuses a reference to anything that is not `inputs` or an upstream node.
4. **The request runs registry content by reference.** Allowed keys:
   - `scenario_run`: `scenario_ids`, `project_id`, `set_id`, `environment_name`,
     `label`, `data_table`, `requires_topology`, `fixtures`.
   - `load_run`: `scenario_ids`, `mix`, `provision_scenario_id`,
     `environment_name`, `label`, `type`, `duration_s`, `workers`, `target_tps`,
     `start_tps`, `end_tps`, `ramp_s`, `base_tps`, `spike_tps`, `spike_every_s`,
     `spike_duration_s`, `connections`.
   - `environment_name` is required. A `scenario_run` needs one of
     `scenario_ids`, `project_id`, `set_id`; a `load_run` needs `scenario_ids`
     or `mix`. Inline `environment`, inline `scenarios`, `dataset`, `debug` and
     any other key are refused at publish and again before the start.
5. **Waiting is a node state.** The node is `starting` (saved before the POST),
   then `running` with `platform_run: {kind, id}` on the row. A watcher polls
   the orchestrator every 5 s (the engine's `retry_s`) with a fresh
   on-behalf-of token until the run is no longer `pending` or `running`. The
   run lock is not held while waiting, so cancel and decide stay responsive.
   After a restart `reconcile` re-attaches the watcher from the row. A node
   found `starting` after a restart is failed with "start outcome unknown";
   it is never replayed.
6. **A red verdict is data.** A finished run ends the node `done` with
   `{kind, run_id, status, passed, environment, label, summary}`. `passed` is
   the platform's own status: `passed` for a scenario run, `completed` for a
   load run. A load run that ran to its end is `passed` whatever its error
   count, and so is one an operator stopped from its own page (the
   orchestrator ends both `completed`); a `condition` judges the numbers.
   `environment` and `label` fall back to the approved request when the
   platform's answer names neither (a live load run). `summary` is a headline, not the
   report: for a scenario run `status`, `total`, `passed`, `not_passed` and up
   to 20 `not_passed_scenarios` (`scenario_id`, `name`, `status`); for a load
   run `sent`, `received`, `errors`, `aborted`, `throttled`, `late_replies`,
   `tps`, `target_tps`, `elapsed_s`, `send_elapsed_s`, `last_error`, `p50_ms`,
   `p95_ms`, `p99_ms`, `max_ms`. Steps and wire logs stay in the orchestrator.
   A `condition` routes on `${node.passed}`. The node is `failed` only when
   the start is refused, the run vanishes (404) or `timeout_s` elapses; a
   cancelled workflow run leaves it `cancelled`.
7. **The engine stops what it started, and only that.** On timeout, cancel or
   a failed sibling it calls `POST /runs/{id}/cancel` or
   `POST /load-runs/{id}/stop` for platform runs whose id is on its own node
   states. Each start is also recorded in `agent_hub_platform_runs`
   (migration 5).
8. **Authority below a gate.** The platform call carries an on-behalf-of token
   (`act` = workflow, version, run). Its `sub` and `roles` are the invoking
   user's when a user started the workflow, otherwise those of the human who
   approved the nearest gate on the executed path. `decide` records the
   approver's roles for this. The same rule now applies to `tool` nodes and
   gated `agent_task` nodes, which is what makes a triggered workflow able to
   act after an approval. Until assessment item 9 lands this is attribution in
   the orchestrator, not a role check.
9. **Workflow triggers.** `WorkflowSpec.triggers` is a list of
   `{kind, interval_sec | daily_at | event, inputs, max_active}` with `kind`
   one of `schedule`, `event`. `inputs` supplies every declared workflow input;
   an event trigger may use `${event.<field>}`, a schedule trigger takes
   literals. Publishing refuses a trigger that leaves an input unset.
   The existing 30 s tick and `POST /events` (and signed
   `/webhooks/events/{event}`) start the run with the role-less principal
   `scheduler` or `event:<name>`.
10. **Trigger fences.**
    - Nothing is triggered while agents are paused.
    - A trigger is skipped while an active run of the same workflow started by
      the same trigger (`event:<name>` or `schedule:<index>`) with identical
      inputs exists (`duplicate`).
    - A trigger is skipped while `max_active` (1 to 20, default 5) triggered
      runs of that workflow are active (`max_active`).
    - An event whose `run_id` is in `agent_hub_platform_runs` triggers no
      workflow (`own_run`), so a workflow cannot loop on the runs it started.
    - Skips are returned by `/events` (key `workflows`), counted in
      `/health.wakes` and logged at debug level.
11. **An unattended run never starts traffic by itself.** Follows from 2 and 9:
    a triggered run is read-only until a human approves a gate in that run. A
    nightly regression is started by the orchestrator's `/schedules`; its
    `run.completed` or `run.failed` event triggers the workflow that triages
    and reports; a rerun sits below a gate.
12. **Cost.** No request path changes. One `GET` per waiting `run` node every
    5 s. One row in `agent_hub_platform_runs` per started platform run. One
    indexed lookup per platform event. No new environment variable.

## Options considered

### Mechanism

#### Option A: a `run` node type the engine executes (chosen)

- Pro: nothing model-facing can name it, by construction. Typed fields, a
  verdict, and a wait that survives a restart.
- Con: a second way for a workflow to reach the platform, next to `tool` nodes.

#### Option B: a fourth toolkit tier (`run`) used through `tool` nodes

- Pro: one mechanism; the gate rule for write/execute tools already covers it.
- Con: the registry feeds three model loops (Context 3). The refusal would
  have to hold in `dispatch`, `schemas_for`, `tiers_for_mode`, the agent
  validator and both chat loops, and invariant 3 would add a `StoresBackend`
  op that must never be called. One missed check gives a model a start.

#### Option C: agents propose starts in plan mode, `plan-executor` runs them

- Pro: flexible; the planner picks what to run.
- Con: the model picks the arguments. Rejected by David on 2026-12-23.

#### Option D: do nothing

- Pro: no new surface.
- Con: every workflow ends before the test; triage and reporting stay manual.

### Triggers

#### Option T1: triggers on the workflow definition (chosen)

- Pro: versioned and published with the workflow; one tick and one `/events`
  route serve agents and workflows.
- Con: the engine needs fences against duplicates and loops (Decision 10).

#### Option T2: a "starter" agent with an event trigger that starts the workflow

- Pro: no engine change.
- Con: a model decides whether a workflow starts, and spends tokens to do it.

#### Option T3: orchestrator `/schedules` gains a "workflow" kind

- Pro: one scheduler.
- Con: the orchestrator would learn about agent-hub definitions, against
  ADR-0010 D5 (the orchestrator stays the LLM-free floor). It also gives no
  event trigger.

### Unattended starts

#### Option G1: `run` nodes always gated (chosen)

- Pro: one rule; matches "below an approval"; scheduled traffic stays where a
  human already configured it (`/schedules`).
- Con: a workflow cannot rerun a failed test by itself.

#### Option G2: exempt `environment_name: mock`

- Pro: unattended reruns on the mock environment.
- Con: a second rule to hold on every review, on top of Context 7.

#### Option G3: standing approval given when a scheduled workflow is published

- Pro: fully unattended on real environments.
- Con: an approval that outlives its context; moves the security boundary of
  ADR-0010 D3. Needs its own ADR.

## Trade-off analysis

| | A: `run` node | B: toolkit tier | C: plan-executor |
|---|---|---|---|
| Model can name a start | No, by construction | No, if six checks hold | Yes, behind a gate |
| Who picks the arguments | The workflow author; the approver sees them | Same | The model |
| Verdict available to the workflow | Yes | No (a tool returns at once) | No |
| Survives a restart mid-wait | Yes, from the row | Not applicable | Not applicable |
| New code | Engine executor, validator rule, 4 REST ops | Tier plumbing in 3 packages | A tool and its gate |

## Consequences

Easier: a workflow can run a test, branch on the verdict, hand the run id to
`failure-triage` and report. A failed nightly run can start its own triage
workflow. The approver sees exactly what will run.

Harder: reviewers hold one more rule (a `run` node is always gated, and its
request is frozen at the gate). A rollback to an image from before this ADR
fails to load any published workflow that has a `run` node or a trigger;
retire those workflows first. Triggered runs parked at a gate count against
`max_active` until someone decides them.

Revisit when: a start must be idempotent across an engine crash (needs a
client reference on `POST /runs`); a workflow should rerun by itself on a
named environment (G2 or G3); the orchestrator enforces roles (item 9), at
which point Decision 8 becomes an authorisation.

**Out of scope here:**
- Resilience runs and network start/stop as `run` kinds. A network start
  needs a stop that honours invariant 5 (stop only what the run started).
- `certify` (Go/No-Go sign-off). It stays a human act in the portal.
- `map` nodes, loops, per-subject queues, finding dedup (items 63 to 67).
- Per-workflow RBAC: starting a workflow by hand stays admin-only.
- Changing the two seeded reference workflows. Seeds do not reach an
  installed registry, and no seed carries a trigger.

## Action items

### Phase 1: run nodes

1. [x] `models.py`: `NodeType` gains `run`; `Node` gains `kind`, `request`;
   shape rules.
2. [x] `validate.py`: gate on every path (no mock exemption), allowed request
   keys per kind, required keys, references limited to `inputs` and upstream
   nodes.
3. [x] `payprobe_common/rest_backend.py`: `start_run`, `get_run`, `cancel_run`,
   `stop_load_run` (the REST backend lives once).
4. [x] `store.py`: migration 5 `agent_hub_platform_runs`; `add_platform_run`,
   `is_platform_run`; `reset` truncates it.
5. [x] `engine.py`: freeze requests at the gate, start, watch, timeout,
   reconcile, cancel ownership, acting principal; `decide` records roles.
6. [x] `main.py`: pass the approver's roles to `decide`; token for an acting
   principal.
7. [x] Tests `tests/test_hub_run_nodes.py`: verdict is data and routes a
   condition; the approved request is what is sent; an ungated `run` node is
   refused at publish; inline scenarios refused; timeout cancels the platform
   run; workflow cancel stops only its own run; restart re-attaches; a
   `starting` node is not replayed; a model cannot name a start
   (`test_hub_injection.py`).
   *Found while implementing (2026-12-24):* the watcher reads the run row, and
   it was spawned before the row carried `status: running` and `platform_run`,
   so it read `starting` and exited; the node then waited forever. The start
   now saves the row a second time before the watcher is spawned
   (`_start_run_node`). Cost: one extra `UPDATE` per started platform run.
   *Found while implementing:* the first tests used a fake platform whose
   summaries had fields the orchestrator does not produce (`passed`, `failed`,
   `total`, `p95_ms` at the top level). The real scenario summary is
   `{status, phases, scenarios[], endpoints}` and a live load run answers with
   the coordinator's flat snapshot (`latency_ms.p95`). `runs.verdict` was
   rewritten to those shapes and the test fixtures now copy them.
   *Found while implementing:* the first freeze walked through later
   approval nodes, so with gate, run, gate, run the first inbox claimed both
   runs. It now stops at the next approval
   (`test_each_gate_shows_only_the_runs_it_releases`).
   *Found while implementing:* the example workflow first used the condition
   `rerun.passed`. The expression subset has no attribute access, so the node
   would have failed when it ran; publishing does not check condition syntax.
   The examples use `${rerun.passed} == true`. The missing publish-time check
   is assessment item 69. *Fixed 2026-12-25:* `validate_workflow_spec` reads
   every condition with `exprs.check`.
   *Found while implementing:* `decide` now stores `roles`, `at` and `dev`
   beside `decision`, `by`, `note` in the gate's result; one assertion in
   `test_hub_engine.py` was widened for it.
   *Found while implementing:* a `tool` node labelled `environment: mock`
   whose arguments name no environment is exempt from the gate (ADR-0010 D3)
   and runs against the orchestrator's default environment. Recorded as
   assessment item 68 and fixed 2026-12-25 (dated note in ADR-0010).

### Phase 2: workflow triggers

8. [x] `models.py`: `WorkflowTrigger`, `WorkflowSpec.triggers`.
9. [x] `validate.py`: inputs covered, `${event.*}` only on event triggers.
10. [x] `store.py`: `last_triggered_at`, `active_triggered_runs`.
11. [x] `triggers.py`: workflows on events and schedules with the four fences;
    stats. `main.py`: wiring, `/events` response, `/health`.
12. [x] Tests `tests/test_hub_workflow_triggers.py`: an event starts a run with
    mapped inputs; a schedule starts one when due and not twice; duplicate,
    `max_active`, paused and `own_run` skips; a triggered run cannot pass a
    gate without a human, and acts as the approver after one.
    *Found while implementing:* the fences are checked under an in-process
    lock, so two agent-hub replicas could each start the same triggered run.
    One replica runs today (compose); a second needs a database lock here.
    *Found while implementing:* `own_run` looks the event's `run_id` up in
    `agent_hub_platform_runs`, which is written right after the start returns.
    A platform run that fails before that row lands can trigger a workflow on
    its own failure once. That workflow still stops at its gate.

### Phase 3: surfaces

13. [x] Portal: runs view shows the platform run, its verdict and a link to
    the run report; approvals inbox shows "will run"; Workflows tab shows the
    active version's triggers; guide text. `ng build`.
    Built: `shared/agent-hub-api.service.ts` (types), `agents/workflow-runs`
    (trigger strip, platform run link to `/run-monitor/:id` or `/load/:id`,
    verdict pill, acting principal, stop outcome), `agents/approvals-inbox`
    (the frozen requests are shown without opening the context),
    `agents/agents.component` (guide on the Workflows tab). `ng build` and
    `npm run format:check` pass on the Mac; the click-through is owed.
14. [x] CI: `agent-golden` runs the two new test files.

### Phase 4: docs

15. [x] CLAUDE.md (ADR list, invariant 10), ATLAS §6, §11, §13,
    `payprobe-agents` skill §4, §5, §7, §8, an example workflow in the skill.

### Verified (2026-12-24 and 2026-12-25)

- `cd packages && PYTHONPATH=. python3 -m pytest agent-hub/tests -q` against a
  throwaway PostgreSQL 16: 238 passed (207 before this ADR; 18 in
  `test_hub_run_nodes.py`, 12 in `test_hub_workflow_triggers.py`, 1 added to
  `test_hub_injection.py`).
- `payprobe-assistant/tests`: 63 passed (`rest_backend.py` gained four
  engine-only operations). `mcp-server/tests`: 177 passed (one docstring).
- End to end against the orchestrator's real code, in one process (a one-off
  script, not in the repository): the real engine and the real `RestBackend`
  called the orchestrator's HTTP layer; only the scenario-service fetch was
  stubbed; environment `mock`. Five cases: a red scenario run by
  `scenario_ids` routed a condition on `passed: false`; a 2 s load run ended
  `passed: true` with its numbers; cancelling the workflow run sent
  `POST /runs/{id}/cancel` and the scenario run ended `cancelled`; cancelling
  sent `POST /load-runs/{id}/stop` and the load run ended `completed`; an
  unknown environment failed the node with the orchestrator's 400 text. Every
  allowed request key exists on `CreateRunRequest` / `LoadRunRequest`.
- Portal: `ng build` 0 errors; `npm run format:check` clean.
- Not run: the orchestrator and scenario-service suites (no code changed
  there), the Playwright e2e suite.
- Not verified: a workflow with a `run` node against a running stack (real
  scenario-service, real tokens, the gate decided in the portal), a workflow
  started by a real `run.failed` event from the orchestrator, and the portal
  views in a browser.
