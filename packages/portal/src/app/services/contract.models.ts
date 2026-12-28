import { BadgeTone } from "../shared/ui/badge.component";

/**
 * The contract of a connection (ADR-0022 phase 4): an uploaded OpenAPI 3
 * document, as the registry read it, compared with the connection. Pure
 * types and functions; the calls are in `contracts.service.ts`.
 */

/** The size bound of an upload; the registry enforces the same number. */
export const CONTRACT_MAX_BYTES = 2 * 1024 * 1024;

/** The contract line of a service's interface row. */
export interface InterfaceContract {
  title: string;
  version: string;
  operations: number;
  /** Operations a request or a step already calls. */
  covered: number;
  /** Operations a request calls. */
  with_request: number;
}

export interface ContractParam {
  name: string;
  location: "path" | "query" | "header" | "cookie";
  required: boolean;
  type: string;
}

export interface ScenarioRef {
  id: string;
  name: string;
}

export type OperationState = "request" | "scenario" | "none";

export interface ContractOperation {
  /** The method and the path template as the document writes them. */
  id: string;
  /** The action name the operation proposes. */
  name: string;
  method: string;
  path: string;
  summary: string;
  tag: string;
  deprecated: boolean;
  params: ContractParam[];
  body: "none" | "json" | "form" | "other";
  responses: string[];
  /** Why the operation is limited or not offered, in one sentence. */
  issue: string;
  /** False when no request can be made from it. */
  offered: boolean;
  /** The connection's own action that sends it, or null. */
  action: string | null;
  state: OperationState;
  requests: ScenarioRef[];
  scenarios: ScenarioRef[];
}

export interface UnmatchedAction {
  name: string;
  label: string;
  steps: number;
}

/** An action name that steps use and the connection does not hold. Such a
 *  step is sent to the base URL, not to the operation it was made for. */
export interface LostAction {
  name: string;
  /** What the adapter sends for it: `POST /` or `GET /`. */
  sends: string;
  steps: number;
  requests: ScenarioRef[];
  /** The operation that writes the action again when it is added. */
  operation: string | null;
}

export interface ContractView {
  connection: string;
  kind: string;
  title: string;
  version: string;
  openapi: string;
  file_name: string;
  sha256: string;
  size: number;
  uploaded_at: string;
  uploaded_by: string;
  server_paths: string[];
  operation_count: number;
  covered: number;
  with_request: number;
  orphan: boolean;
  operations: ContractOperation[];
  unmatched_actions: UnmatchedAction[];
  /** Absent from a registry that does not report them. */
  lost_actions?: LostAction[];
}

/** The operations to add so that every lost action is written again. */
export function lostRepairs(lost: readonly LostAction[]): string[] {
  return [...new Set(lost.map((l) => l.operation).filter((o) => !!o))].map(
    (o) => o as string,
  );
}

/** "3 steps name 2 actions this connection does not hold." */
export function lostSentence(lost: readonly LostAction[]): string {
  const steps = lost.reduce((n, l) => n + l.steps, 0);
  return (
    `${steps} ${steps === 1 ? "step names" : "steps name"} ` +
    `${lost.length === 1 ? "an action" : lost.length + " actions"} ` +
    "this connection does not hold."
  );
}

export interface ContractChanges {
  added: string[];
  removed: string[];
  changed: string[];
  added_count: number;
  removed_count: number;
  changed_count: number;
  replaced: boolean;
}

export interface ContractUploaded extends ContractView {
  changes: ContractChanges;
}

export interface NotAdded {
  operation: string;
  reason: string;
}

export interface AddedRequests {
  actions_added: string[];
  requests_created: { id: string; name: string; operation: string }[];
  existing: number;
  skipped: NotAdded[];
  failed: NotAdded[];
  remaining: number;
}

// -- the upload -----------------------------------------------------------------

/** Why a picked file is not sent, or "". The registry checks again. */
export function uploadProblem(file: { name: string; size: number }): string {
  if (!/\.(json|ya?ml)$/i.test(file.name))
    return "Pick a .json, .yaml or .yml file: an OpenAPI 3 document.";
  if (file.size === 0) return "The file is empty.";
  if (file.size > CONTRACT_MAX_BYTES)
    return `The file is ${size(file.size)}. A contract is 2 MB at most.`;
  return "";
}

/** A byte count as a person reads it. */
export function size(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function count(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** What an upload did, in one sentence. */
export function uploadSentence(u: ContractUploaded): string {
  const c = u.changes;
  const read = `Read ${count(u.operation_count, "operation")}`;
  if (!c.replaced) return `${read}.`;
  if (!c.added_count && !c.removed_count && !c.changed_count)
    return `${read}. Nothing changed since the last upload.`;
  const parts = [
    c.added_count ? `${c.added_count} new` : "",
    c.changed_count ? `${c.changed_count} changed` : "",
    c.removed_count ? `${c.removed_count} removed` : "",
  ].filter(Boolean);
  return `${read}: ${parts.join(", ")} since the last upload.`;
}

/** What "Add" did, in one sentence. */
export function addedSentence(a: AddedRequests): string {
  const made = a.requests_created.length;
  const written = a.actions_added.length;
  // a repair: the requests were there, only their actions were written again
  if (!made && written && !a.skipped.length && !a.failed.length)
    return (
      `${count(written, "action")} written on the connection again. ` +
      "The requests were already there."
    );
  const parts: string[] = [];
  parts.push(
    made
      ? `Added ${count(made, "request")}`
      : a.existing
        ? "Nothing to add: every picked operation already has a request"
        : "No request was added",
  );
  if (a.actions_added.length)
    parts.push(
      `${count(a.actions_added.length, "action")} written on the connection`,
    );
  if (made && a.existing) parts.push(`${a.existing} already had one`);
  if (a.skipped.length) parts.push(`${a.skipped.length} not offered`);
  if (a.failed.length) parts.push(`${a.failed.length} failed`);
  return `${parts.join(", ")}.`;
}

// -- the line and the meter -----------------------------------------------------

/** "Orders API 1.4.0", or the fallback when the document names neither. */
export function contractName(c: { title: string; version: string }): string {
  return [c.title, c.version].filter(Boolean).join(" ") || "Contract";
}

/** "2 of 8 operations called". */
export function coverageText(covered: number, total: number): string {
  return `${covered} of ${count(total, "operation")} called`;
}

/** Share of the operations something calls, 0 to 100. */
export function coveragePercent(covered: number, total: number): number {
  return total > 0 ? Math.round((covered / total) * 100) : 0;
}

export function coverageTone(covered: number, total: number): BadgeTone {
  if (!total) return "neutral";
  if (covered >= total) return "success";
  return covered ? "warning" : "danger";
}

// -- one operation --------------------------------------------------------------

const METHOD_TONES: Record<string, BadgeTone> = {
  GET: "info",
  POST: "success",
  PUT: "warning",
  PATCH: "warning",
  DELETE: "danger",
};

export function methodTone(method: string): BadgeTone {
  return METHOD_TONES[method.toUpperCase()] ?? "neutral";
}

export function stateLabel(o: ContractOperation): string {
  if (!o.offered) return "Not offered";
  if (o.state === "request") return "Request";
  if (o.state === "scenario") return "In a scenario";
  return "Not called";
}

export function stateTone(o: ContractOperation): BadgeTone {
  if (o.state === "request") return "success";
  if (o.state === "scenario") return "info";
  return o.offered ? "warning" : "neutral";
}

export function stateIcon(o: ContractOperation): string {
  if (o.state === "request") return "check-circle";
  if (o.state === "scenario") return "branch";
  return o.offered ? "alert-circle" : "minus";
}

/** What the state chip says on hover. */
export function stateHint(o: ContractOperation): string {
  const names = (refs: ScenarioRef[]) =>
    refs
      .slice(0, 5)
      .map((r) => r.name)
      .join(", ") + (refs.length > 5 ? ` and ${refs.length - 5} more` : "");
  if (o.state === "request") return `Called by: ${names(o.requests)}`;
  if (o.state === "scenario")
    return `Called by a step of: ${names(o.scenarios)}. No single request yet.`;
  if (!o.offered) return o.issue;
  return "No request and no step calls this operation.";
}

/** "2 parameters · JSON body", or "" when the operation takes nothing. */
export function shapeText(o: ContractOperation): string {
  const parts: string[] = [];
  if (o.params.length) parts.push(count(o.params.length, "parameter"));
  if (o.body === "json") parts.push("JSON body");
  else if (o.body === "form") parts.push("form body");
  else if (o.body === "other") parts.push("body not generated");
  return parts.join(" · ");
}

/** True when "Add" makes a request for it. */
export function addable(o: ContractOperation): boolean {
  return o.offered && o.state !== "request";
}

// -- the list -------------------------------------------------------------------

export type StateFilter = "all" | "open" | "called" | "limited";

export const STATE_FILTERS: readonly { value: StateFilter; label: string }[] = [
  { value: "all", label: "All operations" },
  { value: "open", label: "Without a request" },
  { value: "called", label: "Called" },
  { value: "limited", label: "With a limit" },
];

/** The operations a query and a state filter keep. The query matches every
 *  word against the method, the path, the summary, the tag and the name. */
export function filterOperations(
  operations: readonly ContractOperation[],
  query: string,
  state: StateFilter,
): ContractOperation[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  return operations.filter((o) => {
    if (state === "open" && !addable(o)) return false;
    if (state === "called" && o.state === "none") return false;
    if (state === "limited" && !o.issue) return false;
    if (!words.length) return true;
    const hay =
      `${o.method} ${o.path} ${o.summary} ${o.tag} ${o.name}`.toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}

export interface OperationGroup {
  /** The tag, or "" for operations with none. */
  tag: string;
  operations: ContractOperation[];
  covered: number;
}

/** Operations grouped by their first tag, tags in alphabetical order and
 *  the untagged last, each group in the order given. */
export function operationGroups(
  operations: readonly ContractOperation[],
): OperationGroup[] {
  const by = new Map<string, ContractOperation[]>();
  for (const o of operations) {
    const list = by.get(o.tag) ?? [];
    list.push(o);
    by.set(o.tag, list);
  }
  return [...by.entries()]
    .sort(([a], [b]) => (a === "" ? 1 : b === "" ? -1 : a.localeCompare(b)))
    .map(([tag, list]) => ({
      tag,
      operations: list,
      covered: list.filter((o) => o.state !== "none").length,
    }));
}

/** True when the connection's address does not end with any server path of
 *  the contract: the requests would miss a prefix such as `/v1`. */
export function serverPathMissing(
  address: string,
  serverPaths: readonly string[],
): boolean {
  const paths = serverPaths.filter((p) => p && p !== "/");
  if (!paths.length || !address) return false;
  const base = address.split("?")[0].replace(/\/+$/, "");
  return !paths.some((p) => base.endsWith(p.replace(/\/+$/, "")));
}
