/**
 * The collection of a service (ADR-0022 phase 3): types and pure functions
 * of the Requests section and the request editor.
 *
 * A request is a scenario of exactly one step, an action (Decision 25). It
 * is stored, versioned and run as a scenario; this file only knows how to
 * read one into a small form and write it back without losing what the form
 * has no field for. Nothing here talks to the network.
 */
import {
  Assertion,
  NodeConfig,
  Operator,
  ParamSpec,
  Scenario,
  ScenarioDraft,
  Step,
  UNARY_OPERATORS,
} from "../constructor/scenario.models";
import { InterfaceContract } from "./contract.models";
import { ServiceInterface, ServiceScenario } from "./service.models";

// -- what a request to a connection can be (`GET /connections/{name}/actions`)

export interface ConnectionAction {
  /** The catalog target a step names for this action. */
  target: string;
  name: string;
  label: string;
  /** `connection`: the connection names it. `catalog`: the step catalog. */
  source: "connection" | "catalog";
  group: string;
  payload_hint: Record<string, string>;
  params: ParamSpec[];
  response_fields: string[];
  /** From the connection's contract, when an operation matches the action
   *  (ADR-0022 phase 4): its id, its summary and a sample payload. */
  operation?: string;
  summary?: string;
  sample?: Record<string, unknown> | null;
}

export interface ConnectionActions {
  connection: string;
  type: string;
  mode: string;
  service: string | null;
  actions: ConnectionAction[];
}

// -- the answer of Send (`POST /playground/send-step`) ------------------------

export interface SendCheck {
  field: string;
  operator: string;
  expected?: unknown;
  actual?: unknown;
  passed: boolean;
}

export interface SendAnswer {
  ok: boolean;
  status: string;
  /** `mock`: the mock adapter answered and nothing was dialled. */
  mode: "mock" | "real";
  environment: string;
  target: string;
  action: string;
  connection: string | null;
  group: boolean;
  services: string[];
  request: unknown;
  response: unknown;
  assertions: SendCheck[];
  error: string | null;
  step_duration_ms: number;
  duration_ms: number;
  history_seq: number | null;
}

// -- the list -------------------------------------------------------------------

/** The requests that reach one connection of the service. */
export interface RequestGroup {
  connection: string;
  type: string;
  role: "interface" | "stand_in";
  disabled: boolean;
  /** The contract line of the connection, or null. */
  contract: InterfaceContract | null;
  requests: ServiceScenario[];
}

/** The requests of a service, grouped by the connection each one reaches,
 *  in the order the service lists its connections. A connection with no
 *  request keeps its group, so the page can offer the first one. A request
 *  that reaches two connections of the service (through a group) is listed
 *  under each. */
export function requestsByConnection(
  scenarios: readonly ServiceScenario[],
  interfaces: readonly ServiceInterface[],
): RequestGroup[] {
  const requests = scenarios.filter((s) => s.request);
  return interfaces.map((i) => ({
    connection: i.connection,
    type: i.type,
    role: i.role,
    disabled: i.disabled,
    contract: i.contract ?? null,
    requests: requests.filter((r) => r.connections.includes(i.connection)),
  }));
}

/** The groups with only the requests a query matches: words in the name,
 *  the action or the connection. Groups left empty by the query are
 *  dropped; with no query every group stays. */
export function filterRequests(
  groups: readonly RequestGroup[],
  query: string,
): RequestGroup[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return [...groups];
  return groups
    .map((g) => ({
      ...g,
      requests: g.requests.filter((r) => {
        const hay = `${r.name} ${r.action ?? ""} ${g.connection}`.toLowerCase();
        return words.every((w) => hay.includes(w));
      }),
    }))
    .filter((g) => g.requests.length);
}

export function requestCount(groups: readonly RequestGroup[]): number {
  return new Set(groups.flatMap((g) => g.requests.map((r) => r.id))).size;
}

// -- the form -------------------------------------------------------------------

export interface RequestCheck {
  field: string;
  operator: Operator;
  expected: unknown;
}

/** The editable form of one request. `payload` is the JSON text the user
 *  types. `connection` is the step's pick: a connection, a group, or "" for
 *  a step that goes to the default connection of its type. */
export interface RequestDraft {
  name: string;
  description: string;
  connection: string;
  target: string;
  action: string;
  payload: string;
  checks: RequestCheck[];
}

export type RequestField = keyof RequestDraft;

export const REQUEST_STEP_ID = "step_001";
export const NAME_MAX = 200;

export function blankRequest(connection: string): RequestDraft {
  return {
    name: "",
    description: "",
    connection,
    target: "",
    action: "",
    payload: "{}",
    checks: [],
  };
}

/** True when a stored scenario is a request: one step, an action. */
export function isRequest(sc: Pick<ScenarioDraft, "steps">): boolean {
  const steps = sc.steps ?? [];
  return steps.length === 1 && (steps[0].kind ?? "action") === "action";
}

function pretty(value: unknown): string {
  return JSON.stringify(value ?? {}, null, 2);
}

/** The form of a stored request. Call only when {@link isRequest} holds. */
export function draftOf(sc: ScenarioDraft): RequestDraft {
  const step = sc.steps[0];
  return {
    name: sc.name ?? "",
    description: sc.description ?? "",
    connection: String(step.config?.connection ?? ""),
    target: step.target ?? "",
    action: step.action ?? "",
    payload:
      typeof step.payload === "string" ? step.payload : pretty(step.payload),
    checks: (step.assertions ?? []).map((a) => ({
      field: a.field,
      operator: a.operator,
      expected: a.expected,
    })),
  };
}

/** The payload text as an object, or why it cannot be sent. */
export function parsePayload(text: string): {
  value: Record<string, unknown> | null;
  problem: string;
} {
  const t = text.trim();
  if (!t) return { value: {}, problem: "" };
  let parsed: unknown;
  try {
    parsed = JSON.parse(t);
  } catch (e) {
    return {
      value: null,
      problem: `The payload is not valid JSON: ${(e as Error).message}`,
    };
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed))
    return {
      value: null,
      problem: 'The payload is a JSON object: { "field": value }.',
    };
  return { value: parsed as Record<string, unknown>, problem: "" };
}

/** What the user typed as an expected value: JSON when it parses (a number,
 *  true, an object), the text itself otherwise. The scenario editor reads
 *  the field the same way. */
export function parseExpected(raw: string): unknown {
  try {
    return JSON.parse(raw);
  } catch {
    return raw;
  }
}

export function expectedText(value: unknown): string {
  if (value === undefined || value === null) return "";
  return typeof value === "string" ? value : JSON.stringify(value);
}

export function isUnary(op: string): boolean {
  return UNARY_OPERATORS.has(op);
}

function assertionsOf(checks: readonly RequestCheck[]): Assertion[] {
  return checks
    .filter((c) => c.field.trim())
    .map((c) =>
      isUnary(c.operator)
        ? { field: c.field.trim(), operator: c.operator }
        : {
            field: c.field.trim(),
            operator: c.operator,
            expected: c.expected ?? "",
          },
    );
}

/** The scenario document of a request. With `base` (the stored scenario) it
 *  changes only what the form edits: name, description and the one step's
 *  target, action, payload, checks and pick. Variables, pools, tags, the
 *  step's other settings and its id stay as stored. Without `base` it is a
 *  new `component` scenario. Call only when the payload parses. */
export function scenarioOf(
  d: RequestDraft,
  base: ScenarioDraft | null,
): ScenarioDraft {
  const old: Step | null = base && isRequest(base) ? base.steps[0] : null;
  const config: NodeConfig = { ...(old?.config ?? {}) };
  if (d.connection) config.connection = d.connection;
  else delete config.connection;
  const step: Step = {
    ...(old ?? {}),
    id: old?.id ?? REQUEST_STEP_ID,
    kind: "action",
    target: d.target,
    action: d.action,
    payload: parsePayload(d.payload).value ?? {},
    assertions: assertionsOf(d.checks),
    config,
  };
  const shell: ScenarioDraft = base
    ? { ...base }
    : {
        name: "",
        description: "",
        tags: [],
        stop_on_failure: true,
        timeout_ms: 30000,
        test_class: "component",
        steps: [],
        variables: {},
        edges: [],
      };
  return {
    ...shell,
    name: d.name.trim(),
    description: d.description.trim(),
    steps: [step],
    edges: [],
  };
}

/** Everything that stops a save or a send, one sentence each. `actions` is
 *  what the picked connection offers, or null while it is not known. */
export function requestProblems(
  d: RequestDraft,
  actions: readonly ConnectionAction[] | null,
): string[] {
  const out: string[] = [];
  if (!d.name.trim()) out.push("Give the request a name.");
  else if (d.name.trim().length > NAME_MAX)
    out.push(`The name is ${NAME_MAX} characters at most.`);
  if (!d.action.trim())
    out.push(
      actions?.length ? "Pick the action to send." : "Type the action to send.",
    );
  else if (actions?.length && !findAction(actions, d.target, d.action))
    out.push(
      `The connection does not offer the action "${d.action}". Pick one from its list.`,
    );
  if (d.action.trim() && !d.target.trim())
    out.push("The request has no step type. Pick the action again.");
  const payload = parsePayload(d.payload);
  if (payload.problem) out.push(payload.problem);
  d.checks.forEach((c, i) => {
    if (!c.field.trim() && (expectedText(c.expected) || isUnary(c.operator)))
      out.push(`Check ${i + 1}: name the response field to check.`);
  });
  return out;
}

export function findAction(
  actions: readonly ConnectionAction[],
  target: string,
  name: string,
): ConnectionAction | null {
  return (
    actions.find((a) => a.name === name && a.target === target) ??
    actions.find((a) => a.name === name) ??
    null
  );
}

/** Actions grouped for a picker: the connection's own first, then one group
 *  per catalog target, each in the order the registry answered. */
export function actionGroups(
  actions: readonly ConnectionAction[],
): { label: string; actions: ConnectionAction[] }[] {
  const out: { label: string; actions: ConnectionAction[] }[] = [];
  for (const a of actions) {
    const label =
      a.source === "connection" ? "This connection" : a.group || a.target;
    const group = out.find((g) => g.label === label);
    if (group) group.actions.push(a);
    else out.push({ label, actions: [a] });
  }
  return out;
}

/** The step target of a typed action, when the registry offers none for
 *  the connection's type (`grpc`, `mcp`): the family the type belongs to. */
export function fallbackTarget(type: string): string {
  if (
    type === "tcp/header_echo" ||
    type === "payshield" ||
    type === "hsm_client"
  )
    return "hsm";
  if (type.startsWith("tcp/")) return "tcp_iso8583";
  return type;
}

/** A payload skeleton from an action's parameters: the required ones and
 *  those with a default. Empty object when the action declares none. An
 *  action its contract describes starts from the contract's sample. */
export function payloadSkeleton(action: ConnectionAction): string {
  if (action.sample && Object.keys(action.sample).length)
    return pretty(action.sample);
  const out: Record<string, unknown> = {};
  for (const p of action.params ?? []) {
    if (p.type === "format") continue; // a message format is picked in the scenario editor
    if (!p.required && p.default === undefined) continue;
    out[p.name] =
      p.default ??
      (p.type === "number"
        ? 0
        : p.type === "boolean"
          ? false
          : p.type === "json"
            ? {}
            : (p.options?.[0] ?? ""));
  }
  if (!Object.keys(out).length)
    for (const key of Object.keys(action.payload_hint ?? {})) out[key] = "";
  return pretty(out);
}

/** Stable text of a draft, for "unsaved changes". */
export function snapshot(d: RequestDraft | null): string {
  if (!d) return "";
  const payload = parsePayload(d.payload);
  return JSON.stringify({
    ...d,
    name: d.name.trim(),
    description: d.description.trim(),
    // formatting of the JSON text is not a change
    payload: payload.value ? JSON.stringify(payload.value) : d.payload,
    checks: assertionsOf(d.checks),
  });
}

/** The fields whose value differs from the saved one. */
export function changedFields(
  d: RequestDraft,
  saved: RequestDraft,
): Set<RequestField> {
  const a = JSON.parse(snapshot(d)) as Record<string, unknown>;
  const b = JSON.parse(snapshot(saved)) as Record<string, unknown>;
  const out = new Set<RequestField>();
  for (const key of Object.keys(a))
    if (JSON.stringify(a[key]) !== JSON.stringify(b[key]))
      out.add(key as RequestField);
  return out;
}

// -- the answer -------------------------------------------------------------------

/** One line for the result of a send: "Passed · 2 of 2 checks · 41 ms". */
export function answerHeadline(a: SendAnswer): string {
  const word =
    a.status === "passed"
      ? "Passed"
      : a.status === "failed"
        ? "Failed"
        : a.status === "handled"
          ? "Handled failure"
          : "Error";
  const parts = [word];
  if (a.assertions.length) {
    const ok = a.assertions.filter((c) => c.passed).length;
    const n = a.assertions.length;
    parts.push(`${ok} of ${n} ${n === 1 ? "check" : "checks"}`);
  }
  parts.push(
    a.step_duration_ms < 1 ? "under 1 ms" : `${a.step_duration_ms} ms`,
  );
  return parts.join(" · ");
}

/** Why Send is not offered, or "". */
export function sendBlocker(
  problems: readonly string[],
  environments: readonly unknown[] | null,
  environment: string,
): string {
  // a name is needed to save, not to send
  const blocking = problems.filter((p) => !p.startsWith("Give the request"));
  if (blocking.length) return blocking[0];
  if (environments === null) return "Loading the environments.";
  if (!environments.length)
    return "The orchestrator lists no environment to send against.";
  if (!environment) return "Pick the environment to send against.";
  return "";
}

/** A value of the answer as text for the page. */
export function show(value: unknown): string {
  if (value === undefined) return "";
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

/** What the saved scenario would tell a reader: used in "saved as". */
export function savedLabel(sc: Scenario | null): string {
  return sc ? `v${sc.version}` : "not saved";
}
