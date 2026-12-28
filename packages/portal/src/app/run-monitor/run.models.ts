/** Event/stream models mirroring the orchestrator's WebSocket payloads. */

export type RunEventType =
  | "run.started"
  | "phase.update"
  | "step.result"
  | "scenario.result"
  | "run.completed"
  | "debug.paused"
  | "debug.resumed"
  | "load.sample"
  | "load.completed";

export type RunStatus =
  | "pending"
  | "running"
  | "passed"
  | "failed"
  | "blocked"
  | "partial"
  | "error"
  | "cancelled"
  /** ADR-0014: a step failure the author routed (error port / On failure)
   *  that counts as passed. */
  | "handled";

/** A single frame from `GET /runs/{id}/stream`. `id` is the resume cursor. */
export interface RunEvent<T = Record<string, unknown>> {
  id: string;
  type: RunEventType;
  run_id: string;
  data: T;
  ts: number;
}

/** A single step-status change between two runs. */
export interface RunChange {
  scenario: string;
  step: string;
  from: string | null;
  to: string | null;
  kind: "regressed" | "fixed" | "changed" | "added" | "removed";
}

/** Regression diff of a run vs another (GET /runs/{id}/compare). */
export interface RunCompare {
  run_id: string;
  base_run_id: string | null;
  base_found: boolean;
  summary: {
    regressed: number;
    fixed: number;
    changed: number;
    added: number;
    removed: number;
  };
  changes: RunChange[];
}

export interface PhaseUpdate {
  phase: number;
  status: RunStatus;
  total?: number;
  passed?: number;
  /** Phases 2 and 3: a count. Phase 1: the names of the components that
   *  failed the health check (see {@link phaseOneProblems}). */
  failed?: number | string[];
  blocked?: number;
  components?: number;
  recovered?: string[];
  fixture_failed?: string[];
}

export interface StepResult {
  scenario: string;
  phase: number;
  step: string;
  target: string;
  action: string;
  status: RunStatus;
  duration_ms: number;
  assertions: unknown[];
  error: string | null;
  /** Named environment this step was pinned to (per-step override), if any. */
  environment_override?: string | null;
  /** ADR-0014: the route a failure took and its original status. */
  failure_route?: { route: string; status: string } | null;
}

export interface CreateRunRequest {
  environment?: Record<string, unknown>;
  environment_name?: string;
  scenarios?: Record<string, unknown>[];
  scenario_ids?: string[];
  project_id?: string;
  set_id?: string;
  /** Run every scenario that covers this registered service (ADR-0022).
   *  A selector of its own: the orchestrator answers 400 when another one
   *  (`scenarios`, `scenario_ids`, `project_id`, `set_id`) comes with it. */
  service?: string;
  /** Beside `service`: also run the scenarios of every service that depends
   *  on it (ADR-0022 Decision 47). Without `service` the answer is 400. */
  with_dependents?: boolean;
  label?: string;
  debug?: boolean;
  breakpoints?: string[];
  /** Data-driven: fan the scenario out over the rows of this global table. */
  data_table?: string;
  /** Data-driven: fan the scenario out over these inline rows. */
  dataset?: Record<string, unknown>[];
  /** Gate: this network (historical field name) must be live first, else 424. */
  requires_topology?: string;
  /** ADR-0012 run-level fixtures: saved scenarios run once around the whole run
   * (before: seed, after: verify / purge). Needs PAYPROBE_RUN_FIXTURES on the
   * orchestrator; refused with 400 otherwise. */
  fixtures?: { before?: string[]; after?: string[] };
}

/** A bundled environment the editor's Execute picker can run against. */
export interface EnvironmentInfo {
  name: string;
  label: string;
  description: string;
  /** `mock`: the mock adapter answers and nothing is dialled. Absent from an
   *  orchestrator older than ADR-0022 phase 3. */
  mode?: string;
}

export interface CreateRunResponse {
  run_id: string;
  status: RunStatus;
  /** Echo of the request's flag. Absent from an orchestrator older than the
   *  flag, which ignored it and ran the service alone. */
  with_dependents?: boolean;
}

/** Rolled-up scenario outcome counts shown in the registry. */
export interface ScenarioCounts {
  total: number;
  passed: number;
  failed: number;
  blocked: number;
}

/** A row in the run history registry (GET /runs). */
export interface RunListItem {
  id: string;
  status: RunStatus;
  environment: string | null;
  label: string | null;
  /** Project this run belongs to (project/set runs); null for ad-hoc runs. */
  project_id: string | null;
  scenario_count: number;
  created_at: string | null;
  started_at: string | null;
  completed_at: string | null;
  scenarios: ScenarioCounts;
}

/** One assertion outcome inside a step. */
export interface AssertionResult {
  field: string;
  operator: string;
  expected: unknown;
  actual: unknown;
  passed: boolean;
}

/** Trace log levels emitted by the engine for a step. */
export type TraceLevel = "info" | "debug" | "wire" | "pass" | "fail" | "error";

/** One structured engine-log line in a step's execution trace. */
export interface TraceEntry {
  level: TraceLevel;
  msg: string;
}

/** A single executed step in a scenario report. */
export interface StepOutcome {
  step_id: string;
  target: string;
  action: string;
  status: RunStatus;
  duration_ms: number;
  request: unknown;
  response: unknown;
  assertions: AssertionResult[];
  error: string | null;
  /** Wall-clock epoch (ms) when the step was dispatched (waterfall layout). */
  started_at_ms?: number;
  /** Adapter wire detail — bytes sent/received, parsed fields. */
  raw_log?: string;
  /** Structured engine-log lines describing the execution process. */
  trace?: TraceEntry[];
  /** Named environment this step was pinned to (per-step override), if any. */
  environment_override?: string | null;
  /** ADR-0014: the route a failure took and its original status. */
  failure_route?: { route: string; status: string } | null;
}

/** A scenario (test case) result within a run. */
export interface ScenarioReport {
  scenario_id: string;
  name: string;
  status: RunStatus;
  steps: StepOutcome[];
  /** ADR-0014: handled failures that did not fail the run, per
   *  "<step>:<route>" with a count. */
  handled?: Record<string, number>;
}

export interface PhaseSummary {
  status: RunStatus;
  total?: number;
  passed?: number;
  /** Phases 2 and 3: a count. Phase 1: the names of the components that
   *  failed the health check (see {@link phaseOneProblems}). */
  failed?: number | string[];
  blocked?: number;
  components?: number;
  failed_targets?: string[];
  /** Phase 1: components healthy only on the retry. */
  recovered?: string[];
  /** Phase 1: "before" fixtures that did not pass. */
  fixture_failed?: string[];
}

/** Why phase 1 (component health checks) failed, by name: the engine writes
 *  the unhealthy components under ``failed`` (a list, unlike phases 2 and 3,
 *  where it is a count), plus ``fixture_failed`` and ``recovered``. A run is
 *  failed when phase 1 is, even if every test case that ran passed. */
export function phaseOneProblems(p: Partial<PhaseSummary> | null | undefined): {
  unhealthy: string[];
  fixtures: string[];
  recovered: string[];
} {
  const list = (v: unknown): string[] =>
    Array.isArray(v) ? v.map((x) => String(x)) : [];
  return {
    unhealthy: list(p?.failed),
    fixtures: list(p?.fixture_failed),
    recovered: list(p?.recovered),
  };
}

export interface RunSummary {
  run_id: string;
  status: RunStatus;
  phases: Record<string, PhaseSummary>;
  scenarios: ScenarioReport[];
  error?: string;
}

/** One evaluated gate inside a Go/No-Go verdict. */
export interface GateCheck {
  id: string;
  ok: boolean;
  detail: string;
}

/** GET result of evaluating a run against a GatePolicy. */
export interface GateResult {
  verdict: "GO" | "NO_GO";
  gates: GateCheck[];
  blocking: string[];
}

/** The provenance stamp embedded in a sign-off (what was tested against what). */
export interface Provenance {
  run_id: string | null;
  scenario_versions: Record<string, string | null>;
  pack: { id?: string; version?: string } | null;
  environment: string | null;
  endpoints: { target?: string; host?: string; port?: number }[];
  system_under_test: { build?: string; source?: string } | null;
  /** The services the run covered and the build each was judged on
   *  (ADR-0022 Decision 45). Absent from a sign-off frozen before it. */
  services?: ProvenanceService[];
  triggered_by: string | null;
  started_at: string | null;
  completed_at: string | null;
  baseline_run_id: string | null;
}

/** One covered service of a sign-off: the build the run was stamped with. */
export interface ProvenanceService {
  service: string;
  build: string | null;
  source: string | null;
  set_by: string | null;
  set_at: string | null;
}

/** One entry in a sign-off's approval trail. */
export interface Approval {
  by: string;
  decision: string;
  note: string;
  at: string;
}

/**
 * One agent's conclusion about the run, as frozen into the sign-off
 * (ADR-0010): a triage-style `verdict`, observer-style `findings`, or the
 * first lines of a free-text answer.
 */
export interface AgentVerdictAnnotation {
  heartbeat_id: string;
  agent: string;
  version: number;
  spec_sha256?: string;
  wake: string;
  status: string;
  finished_at?: string | null;
  model?: string | null;
  error?: string;
  verdict?: {
    category?: string;
    root_cause?: string;
    regression?: unknown;
    next_step?: string;
    regression_evidence?: { verdict?: string; claimed?: unknown };
  };
  findings?: { severity?: string; subject?: string; headline?: string }[];
  text?: string;
}

/**
 * Advisory annotations frozen with a snapshot. Shown to the signer, never a
 * gate input and outside `content_hash` (the block says so itself).
 */
export interface SignoffAnnotations {
  agent_verdicts?: {
    source: string;
    subject: string;
    advisory: boolean;
    counted_in_gate: boolean;
    in_content_hash: boolean;
    fetched_at: string;
    available: boolean;
    error?: string;
    verdicts: AgentVerdictAnnotation[];
  };
}

/** An immutable Go/No-Go sign-off snapshot (POST /runs/{id}/certify). */
export interface Signoff {
  id: string;
  run_id: string;
  project: string | null;
  pack: string | null;
  environment: string | null;
  verdict: "GO" | "NO_GO";
  gate_result: GateResult;
  provenance: Provenance;
  content_hash: string;
  summary: RunSummary | null;
  /** absent on snapshots frozen before ADR-0010 */
  annotations?: SignoffAnnotations;
  created_at: string;
  created_by: string;
  frozen: boolean;
  approvals: Approval[];
}

/** Full run detail (GET /runs/{id}) backing the report view. */
export interface RunDetail {
  id: string;
  status: RunStatus;
  environment: string | null;
  label: string | null;
  project_id: string | null;
  scenario_count: number;
  created_at: string | null;
  started_at: string | null;
  completed_at: string | null;
  summary: RunSummary | null;
  /** The registered services the run reached (ADR-0022), by name. Empty for
   *  a run that reached none and for runs older than the stamp. */
  services?: Record<string, { scenario_ids?: string[] }>;
}
