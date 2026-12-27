/**
 * Security page model (ADR-0021 phase 1): the types the orchestrator's
 * `/security/*` routes answer with, the status vocabulary (one place for every
 * chip's label, icon, tone and tooltip) and the pure functions the views
 * share. No Angular, no HTTP.
 */

export type Tone =
  | "brand"
  | "success"
  | "warning"
  | "danger"
  | "info"
  | "neutral";

export interface ChipMeta {
  label: string;
  icon: string;
  tone: Tone;
  /** One sentence for the tooltip: what this state means for the operator. */
  hint: string;
}

// -- what the API answers ---------------------------------------------------------

export interface StopState {
  by: string;
  at: string;
  seq: number;
}

export interface SecurityState {
  enabled: boolean;
  stopped: StopState | null;
  /** Why identities on this installation prove nothing, or null. */
  untrusted: string | null;
  persistent: boolean;
  scope_key_shared: boolean;
  ceilings: {
    max_rps: number;
    max_requests: number;
    max_duration_s: number;
    record_max_days: number;
  };
  techniques: string[];
  schemes: string[];
  phase: number;
}

export type EnvClass = "test" | "production" | null;

export interface OverviewEnvironment {
  name: string;
  label: string;
  description: string;
  classification: EnvClass;
  by: string | null;
  at: string | null;
  /** A class was set for an earlier record of this name; it no longer counts. */
  stale: boolean;
  records: { valid: number; draft: number };
  /** Finding counts for this environment (ADR-0021 phase 2). */
  findings?: {
    open: number;
    fixed: number;
    accepted: number;
    critical: number;
    high: number;
  };
  last_run: {
    id: string;
    status: string;
    started_at: string;
    started_by: string;
    stop_reason: string | null;
  } | null;
}

export interface Overview {
  environments: OverviewEnvironment[];
  registry_error: string | null;
  stopped: StopState | null;
  running: number;
}

export interface RecordTarget {
  scheme: string;
  host: string;
  port: number;
  addresses?: string[];
}

export interface CardRange {
  name: string;
  bin: string;
  length: number | null;
  brand: string;
}

export type RecordState =
  | "draft"
  | "approved"
  | "expired"
  | "not_yet_valid"
  | "revoked";

export interface AuthRecord {
  id: string;
  name: string;
  owner: string;
  environment: string;
  targets: RecordTarget[];
  techniques: string[];
  test_card_ranges: CardRange[];
  limits: { max_rps: number; max_requests: number; max_duration_s: number };
  not_before: string;
  not_after: string;
  created_by: string;
  created_at: string;
  approved_by: string | null;
  approved_at: string | null;
  revoked_by: string | null;
  revoked_at: string | null;
  status: "draft" | "approved" | "revoked";
  state: RecordState;
  content_hash: string | null;
  /** Approved while identities were untrusted: loopback targets only. */
  untrusted?: boolean;
}

/** What the page sends to create a draft. Ranges are named, not defined. */
export interface RecordDraft {
  name: string;
  owner: string;
  environment: string;
  targets: RecordTarget[];
  techniques: string[];
  test_card_ranges: string[];
  not_after: string;
  limits: { max_rps: number; max_requests: number; max_duration_s: number };
}

export interface AuditRow {
  seq: number;
  ts: string;
  actor: string;
  roles: string[];
  action: string;
  object: string;
  object_hash: string;
  detail: Record<string, unknown>;
  prev_hash: string;
  row_hash: string;
}

export interface AuditPage {
  rows: AuditRow[];
  next_before: number | null;
}

export interface AuditVerdict {
  ok: boolean;
  rows: number;
  head?: string;
  broken_at?: number;
  reason?: string;
}

// -- tabs ----------------------------------------------------------------------

export type SecurityTab =
  | "overview"
  | "authorisations"
  | "runs"
  | "findings"
  | "audit";

export const TAB_ORDER: SecurityTab[] = [
  "overview",
  "authorisations",
  "runs",
  "findings",
  "audit",
];

export const TAB_META: Record<
  SecurityTab,
  { label: string; icon: string; what: string }
> = {
  overview: {
    label: "Overview",
    icon: "eye",
    what: "Which environments may be tested",
  },
  authorisations: {
    label: "Authorisations",
    icon: "clipboard",
    what: "Who allowed which hosts, until when",
  },
  runs: {
    label: "Runs",
    icon: "play",
    what: "Start a check and watch it run",
  },
  findings: {
    label: "Findings",
    icon: "alert-circle",
    what: "What failed, the fix, and the gate",
  },
  audit: {
    label: "Audit",
    icon: "list",
    what: "Every act, in a chain that shows a change",
  },
};

export function tabOf(param: string | null | undefined): SecurityTab {
  return (TAB_ORDER as string[]).includes(param ?? "")
    ? (param as SecurityTab)
    : "overview";
}

/** The router commands for a tab (`/security` is the Overview itself). */
export function tabLink(tab: SecurityTab): string[] {
  return tab === "overview" ? ["/security"] : ["/security", tab];
}

// -- the status vocabulary -------------------------------------------------------

export const CLASS_META: Record<"test" | "production" | "none", ChipMeta> = {
  test: {
    label: "Test",
    icon: "check",
    tone: "success",
    hint: "An admin said this is a test environment. A security run also needs an approved authorisation record.",
  },
  production: {
    label: "Production",
    icon: "lock",
    tone: "danger",
    hint: "Never attacked. No record and no setting changes that.",
  },
  none: {
    label: "Unclassified",
    icon: "help",
    tone: "neutral",
    hint: "Nobody said what this environment is, so it is refused. An admin classifies it on the Environments page.",
  },
};

export function classMeta(cls: EnvClass | undefined): ChipMeta {
  return CLASS_META[cls ?? "none"];
}

export const RECORD_STATE_META: Record<RecordState, ChipMeta> = {
  draft: {
    label: "Draft",
    icon: "pencil",
    tone: "info",
    hint: "Waits for a second person with the security role. Nothing can start under a draft.",
  },
  approved: {
    label: "Approved",
    icon: "check",
    tone: "success",
    hint: "Inside its window. A security run may start under it.",
  },
  not_yet_valid: {
    label: "Not yet valid",
    icon: "clock",
    tone: "warning",
    hint: "Approved, but its window has not begun.",
  },
  expired: {
    label: "Expired",
    icon: "clock",
    tone: "neutral",
    hint: "Its window is over. Create a new record: an approved record cannot be changed.",
  },
  revoked: {
    label: "Revoked",
    icon: "x",
    tone: "danger",
    hint: "Withdrawn. Final: nothing starts under it again.",
  },
};

export const RUN_STATUS_META: Record<string, ChipMeta> = {
  running: {
    label: "Running",
    icon: "pulse",
    tone: "info",
    hint: "A security run is sending traffic now.",
  },
  passed: {
    label: "Passed",
    icon: "check",
    tone: "success",
    hint: "The run finished and every step passed.",
  },
  failed: {
    label: "Failed",
    icon: "x",
    tone: "danger",
    hint: "The run finished and a step failed.",
  },
  stopped: {
    label: "Stopped",
    icon: "stop",
    tone: "warning",
    hint: "Stopped by a person, by stop-all or by its own fence (a limit, a card outside the test ranges).",
  },
  error: {
    label: "Error",
    icon: "x",
    tone: "danger",
    hint: "The run could not execute.",
  },
};

export function runMeta(status: string): ChipMeta {
  return (
    RUN_STATUS_META[status] ?? {
      label: status,
      icon: "info",
      tone: "neutral",
      hint: "",
    }
  );
}

/** Audit actions in the words of the page. */
export const ACTION_META: Record<string, ChipMeta> = {
  record_created: {
    label: "Record created",
    icon: "plus",
    tone: "info",
    hint: "A draft authorisation record was created.",
  },
  record_approved: {
    label: "Record approved",
    icon: "check",
    tone: "success",
    hint: "A second person approved the record. Its content is frozen from here.",
  },
  record_revoked: {
    label: "Record revoked",
    icon: "x",
    tone: "danger",
    hint: "The record was withdrawn.",
  },
  class_changed: {
    label: "Class changed",
    icon: "box",
    tone: "warning",
    hint: "An admin set or removed the class of an environment.",
  },
  run_started: {
    label: "Run started",
    icon: "play",
    tone: "brand",
    hint: "A security run started under a record.",
  },
  run_stopped: {
    label: "Run stopped",
    icon: "stop",
    tone: "warning",
    hint: "A security run was stopped, by a person or by its own fence.",
  },
  stop_all: {
    label: "Stop all",
    icon: "stop",
    tone: "danger",
    hint: "Every security run was stopped and new ones are refused.",
  },
  resume: {
    label: "Resumed",
    icon: "play",
    tone: "success",
    hint: "Security runs may start again.",
  },
};

export function actionMeta(action: string): ChipMeta {
  return (
    ACTION_META[action] ?? {
      label: action,
      icon: "info",
      tone: "neutral",
      hint: "",
    }
  );
}

export const TECHNIQUE_LABEL: Record<string, string> = {
  mac_tamper: "MAC tamper",
  frame_fuzz: "Frame fuzzing",
  duplicate: "Duplicate and replay",
  cryptogram_replay: "Cryptogram replay",
  webhook_forgery: "Webhook forgery",
  cross_tenant: "Cross-tenant access",
  idempotency_conflict: "Idempotency conflict",
  card_testing_burst: "Card-testing burst",
  data_leak: "Sensitive data leak",
  tls_policy: "TLS policy",
};

// -- pure helpers ------------------------------------------------------------------

export function targetLabel(t: RecordTarget): string {
  return `${t.scheme}://${t.host}:${t.port}`;
}

/** "3 min ago", "2 h ago", "5 d ago"; "in 4 d" for a time ahead. */
export function ago(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "";
  const at = Date.parse(iso);
  if (Number.isNaN(at)) return "";
  const diff = Math.round((now - at) / 1000);
  const abs = Math.abs(diff);
  const text =
    abs < 60
      ? `${abs} s`
      : abs < 3600
        ? `${Math.round(abs / 60)} min`
        : abs < 86400
          ? `${Math.round(abs / 3600)} h`
          : `${Math.round(abs / 86400)} d`;
  return diff >= 0 ? `${text} ago` : `in ${text}`;
}

/** An ISO time as local date and time, without seconds. */
export function when(iso: string | null | undefined): string {
  if (!iso) return "";
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return iso;
  return at.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** `host:port` typed by a person, as a target. Null when it is not one. */
export function parseTarget(scheme: string, text: string): RecordTarget | null {
  const value = text.trim();
  const cut = value.lastIndexOf(":");
  if (cut <= 0) return null;
  const host = value.slice(0, cut).trim();
  const port = Number(value.slice(cut + 1));
  if (!host || !Number.isInteger(port) || port < 1 || port > 65535) return null;
  if (/[\s/*,]/.test(host)) return null;
  return { scheme, host, port };
}

/** The value of `<input type="datetime-local">` for a time `days` from now. */
export function localInputValue(days: number, now = new Date()): string {
  const at = new Date(now.getTime() + days * 86400_000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return (
    `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}` +
    `T${pad(at.getHours())}:${pad(at.getMinutes())}`
  );
}

/** A short form of a hash for a table cell. The full value is the tooltip. */
export function shortHash(hash: string | null | undefined): string {
  return hash ? `${hash.slice(0, 10)}…` : "";
}

/** The detail of an audit row as `key: value` pairs a person can read. */
export function detailPairs(detail: Record<string, unknown>): string[] {
  return Object.entries(detail ?? {})
    .filter(([, v]) => v !== null && v !== "" && v !== undefined)
    .map(
      ([k, v]) =>
        `${k}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`,
    );
}

/** The server's refusal text of a failed call, or a fallback. */
export function refusalText(err: unknown, fallback: string): string {
  const body = (err as { error?: unknown })?.error;
  const detail = (body as { detail?: unknown })?.detail;
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] as { msg?: string; loc?: unknown[] };
    return `${(first.loc ?? []).slice(1).join(".")}: ${first.msg ?? "not valid"}`;
  }
  const status = (err as { status?: number })?.status;
  return status ? `${fallback} (HTTP ${status})` : fallback;
}

/**
 * Whether a security run could start against an environment now, in one
 * chip. The server decides again when a run starts: this is what the page
 * already knows.
 */
export function readiness(
  env: OverviewEnvironment,
  stopped: StopState | null,
): ChipMeta {
  if (env.classification === "production")
    return {
      label: "Refused",
      icon: "lock",
      tone: "danger",
      hint: "A production environment is never attacked.",
    };
  if (env.classification !== "test")
    return {
      label: "Refused",
      icon: "x",
      tone: "neutral",
      hint: env.stale
        ? "The environment was deleted and made again since it was classified. An admin classifies it again on the Environments page."
        : "Unclassified. An admin sets the class on the Environments page.",
    };
  if (!env.records.valid)
    return {
      label: "Needs a record",
      icon: "clipboard",
      tone: "warning",
      hint: env.records.draft
        ? "A draft record waits for approval by a person with the security role."
        : "No approved authorisation record names this environment.",
    };
  if (stopped)
    return {
      label: "Stopped",
      icon: "stop",
      tone: "warning",
      hint: "Stop all is on. A person with the security role resumes.",
    };
  return {
    label: "Ready",
    icon: "check",
    tone: "success",
    hint: "Test class and an approved record inside its window. A run may start against the hosts the record names.",
  };
}

// -- the path: what to do next -------------------------------------------------

export type StepState = "done" | "next" | "blocked" | "later";

/** What the button of a step does. The page maps it to a route or an act. */
export type StepAction =
  | "environments"
  | "users"
  | "new-record"
  | "show-drafts"
  | "show-approved"
  | "resume"
  | "sign-in-again";

export interface PathStep {
  key: "environment" | "record" | "approval" | "run";
  title: string;
  state: StepState;
  /** One line of fact: what the page knows about this step now. */
  fact: string;
  /** What to do, for the step that is next or blocked. */
  todo: string;
  action: StepAction | null;
  actionLabel: string;
}

export interface PathInput {
  environments: OverviewEnvironment[];
  records: AuthRecord[];
  stopped: StopState | null;
  untrusted: boolean;
  roles: string[];
  username: string;
  /** Users who hold the security role, or null when this person may not list users. */
  approvers: string[] | null;
}

function names(list: string[], max = 3): string {
  const head = list.slice(0, max).join(", ");
  return list.length > max ? `${head} and ${list.length - max} more` : head;
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/**
 * The four steps from an empty installation to a security run, each with its
 * state now. At most one step is "next" or "blocked": that is the thing to do.
 * The page only reads: every rule is checked again by the server.
 */
export function pathSteps(p: PathInput): PathStep[] {
  const admin = p.roles.includes("admin");
  const creator = admin || p.roles.includes("operator");
  const approver = p.roles.includes("security");
  const test = p.environments.filter((e) => e.classification === "test");
  const testNames = new Set(test.map((e) => e.name));
  const drafts = p.records.filter((r) => r.state === "draft");
  const approved = p.records.filter((r) => r.state === "approved");
  const others = (p.approvers ?? []).filter((u) => u !== p.username);

  // 1. a test environment
  const env: PathStep = {
    key: "environment",
    title: "Mark a test environment",
    state: "done",
    fact: `${test.length} of ${p.environments.length} are test: ${names(test.map((e) => e.label))}`,
    todo: "",
    action: null,
    actionLabel: "",
  };
  if (!test.length) {
    env.fact = p.environments.length
      ? `None of the ${plural(p.environments.length, "environment", "environments")} is marked test`
      : "The registry has no environment";
    if (!p.environments.length) {
      env.state = "next";
      env.todo =
        "Create an environment on the Environments page. It holds the connections of the system you want to test.";
      env.action = "environments";
      env.actionLabel = "Open Environments";
    } else if (admin) {
      env.state = "next";
      env.todo =
        'Open the environment you want to test on the Environments page and set "Security class" to Test.';
      env.action = "environments";
      env.actionLabel = "Open Environments";
    } else {
      env.state = "blocked";
      env.todo =
        "Only an admin sets the class of an environment. Ask an admin to mark the test environment.";
    }
  }

  // 2. a record
  const live = [...drafts, ...approved];
  const record: PathStep = {
    key: "record",
    title: "Create an authorisation record",
    state: "done",
    fact: [
      approved.length ? `${approved.length} approved` : "",
      drafts.length ? plural(drafts.length, "draft", "drafts") : "",
    ]
      .filter(Boolean)
      .join(", "),
    todo: "",
    action: null,
    actionLabel: "",
  };
  if (!live.length) {
    record.fact = p.records.length
      ? "No record is a draft or valid now"
      : "No record yet";
    if (env.state !== "done") {
      record.state = "later";
    } else if (creator) {
      record.state = "next";
      record.todo =
        "Name the exact hosts and ports a run may connect to, and until when. The form offers the connections of the environment.";
      record.action = "new-record";
      record.actionLabel = "New record";
    } else {
      record.state = "blocked";
      record.todo =
        "Only an admin or an operator creates a record. Ask one of them.";
    }
  }

  // 3. approval
  const approval: PathStep = {
    key: "approval",
    title: "Get it approved",
    state: "done",
    fact: `${approved.length} approved and inside ${approved.length === 1 ? "its" : "their"} window`,
    todo: "",
    action: null,
    actionLabel: "",
  };
  if (!approved.length) {
    approval.fact = drafts.length
      ? `${plural(drafts.length, "draft waits", "drafts wait")} for approval`
      : "Nothing to approve yet";
    if (record.state !== "done") {
      approval.state = "later";
    } else {
      // only a draft whose environment is test can be approved at all
      const ready = drafts.filter((r) => testNames.has(r.environment));
      const waiting = drafts.filter((r) => !testNames.has(r.environment));
      const mine = ready.filter((r) => r.created_by === p.username);
      const approvable = p.untrusted
        ? ready
        : ready.filter((r) => r.created_by !== p.username);
      const askOthers =
        p.approvers === null
          ? "Ask one of them."
          : others.length
            ? `Ask ${names(others)}.`
            : "Nobody else has the security role yet: an admin adds it to a user on the Users page.";
      const toUsers = admin && p.approvers !== null && !others.length;
      if (!ready.length) {
        approval.state = "blocked";
        approval.todo = `The environment of the draft (${names([...new Set(waiting.map((r) => r.environment))])}) is not marked test, so approval is refused. An admin sets its class on the Environments page.`;
        approval.action = admin ? "environments" : null;
        approval.actionLabel = "Open Environments";
      } else if (approver && approvable.length) {
        approval.state = "next";
        approval.todo = p.untrusted
          ? "Read the draft and press Approve on its row. In dev mode the creator may approve."
          : "Read the draft and press Approve on its row. Approval freezes the hosts and their addresses.";
        approval.action = "show-drafts";
        approval.actionLabel = "Show the drafts";
      } else if (!approver && p.untrusted) {
        approval.state = "blocked";
        approval.todo = admin
          ? "Approval needs the security role, also in dev mode. Add it to your user on the Users page, then sign out and sign in again: the role is read when you sign in."
          : "Approval needs the security role. Ask an admin to add it to your user, then sign out and sign in again.";
        approval.action = admin ? "users" : null;
        approval.actionLabel = "Open Users";
      } else if (approver) {
        // trusted, and every draft that could be approved is this person's own
        approval.state = "blocked";
        approval.todo = `You created ${mine.length === 1 ? "this draft" : "these drafts"}, so a second person with the security role approves. ${askOthers}`;
        approval.action = toUsers ? "users" : null;
        approval.actionLabel = "Open Users";
      } else {
        approval.state = "blocked";
        approval.todo = `Approval needs a person with the security role who did not create the draft. ${askOthers}`;
        approval.action = toUsers ? "users" : null;
        approval.actionLabel = "Open Users";
      }
    }
  }

  // 4. a run
  const run: PathStep = {
    key: "run",
    title: "Start a security run",
    state: "later",
    fact: "Needs an approved record",
    todo: "",
    action: null,
    actionLabel: "",
  };
  if (approval.state === "done") {
    if (p.stopped) {
      run.state = "blocked";
      run.fact = `Stop all is on since ${when(p.stopped.at)}`;
      run.todo = approver
        ? "Nothing starts while stop all is on. Resume when it is safe."
        : "Nothing starts while stop all is on. A person with the security role resumes.";
      run.action = approver ? "resume" : null;
      run.actionLabel = "Resume";
    } else {
      run.state = "next";
      run.fact = `Ready under ${plural(approved.length, "record", "records")}`;
      run.todo =
        "This release has no Start button: the Runs page comes with the first checks. Today a run starts through the API, by an admin or operator" +
        (p.untrusted ? "" : " who did not approve the record") +
        ". The row of an approved record shows the call.";
      run.action = "show-approved";
      run.actionLabel = "Show the call";
    }
  }
  return [env, record, approval, run];
}

/** What this person may do in the Security group, from the roles of the session. */
export function abilities(roles: string[]): {
  can: string[];
  cannot: string[];
} {
  const admin = roles.includes("admin");
  const operator = roles.includes("operator");
  const security = roles.includes("security");
  const can: string[] = [];
  const cannot: string[] = [];
  if (admin) can.push("set the class of an environment");
  else cannot.push("set the class of an environment (admin)");
  if (admin || operator) can.push("create a record and start a run");
  else cannot.push("create a record or start a run (admin or operator)");
  if (security) can.push("approve a record and resume");
  else cannot.push("approve a record or resume (security)");
  if (admin || operator || security) can.push("revoke a record");
  can.push("stop all");
  return { can, cannot };
}

// -- targets the registry already knows ------------------------------------------

/** True for a host that is this machine by its text (no lookup is made). */
export function isLoopbackHost(host: string): boolean {
  const h = host
    .trim()
    .toLowerCase()
    .replace(/^\[|\]$/g, "");
  return h === "localhost" || h === "::1" || /^127(\.\d{1,3}){3}$/.test(h);
}

export interface TargetSuggestion {
  /** The connection of the registry this target comes from. */
  connection: string;
  target: RecordTarget;
  /** The host or port differs from the base because of this environment's overrides. */
  overridden: boolean;
  /** Why a run cannot use it, or "" when it can be picked. */
  blocked: string;
  /** A warning that does not stop the pick, or "". */
  warning: string;
}

function urlTarget(url: unknown): RecordTarget | null {
  try {
    const u = new URL(String(url ?? ""));
    const scheme = u.protocol.replace(":", "");
    if (scheme !== "http" && scheme !== "https") return null;
    const port = u.port ? Number(u.port) : scheme === "https" ? 443 : 80;
    return u.hostname ? { scheme, host: u.hostname.toLowerCase(), port } : null;
  } catch {
    return null;
  }
}

/**
 * The targets a record for `environment` would most likely name: every
 * outbound tcp or http connection of the registry, with this environment's
 * overrides applied. A hint only: the server reads the run's real endpoints
 * when it starts and refuses any that the record does not name.
 */
export function targetSuggestions(
  connections: Record<string, unknown>[],
  environment: string,
  untrusted: boolean,
): { suggestions: TargetSuggestion[]; skipped: number; unreadable: number } {
  const out: TargetSuggestion[] = [];
  let skipped = 0;
  // tcp or http, but the host or port is a variable or empty here
  let unreadable = 0;
  for (const doc of connections ?? []) {
    const name = String(doc["name"] ?? "");
    if (!name) continue;
    const overrides =
      ((doc["environment_overrides"] ?? {}) as Record<string, unknown>)[
        environment
      ] ?? {};
    const cfg = { ...doc, ...(overrides as Record<string, unknown>) };
    const impl = String(cfg["adapter"] ?? cfg["type"] ?? "");
    if (cfg["disabled"] === true || cfg["mode"] === "inbound") continue;
    let target: RecordTarget | null = null;
    if (impl === "http") target = urlTarget(cfg["base_url"]);
    else if (impl === "tcp") {
      const host = String(cfg["host"] ?? "")
        .trim()
        .toLowerCase();
      const port = Number(cfg["port"]);
      if (host && Number.isInteger(port) && port > 0 && port < 65536)
        target = { scheme: "tcp", host, port };
    } else {
      skipped += 1;
      continue;
    }
    if (!target) {
      unreadable += 1;
      continue;
    }
    const base = impl === "http" ? urlTarget(doc["base_url"]) : null;
    const overridden =
      impl === "http"
        ? !!base && targetLabel(base) !== targetLabel(target)
        : String(doc["host"] ?? "")
            .trim()
            .toLowerCase() !== target.host ||
          Number(doc["port"]) !== target.port;
    out.push({
      connection: name,
      target,
      overridden,
      blocked:
        cfg["external"] === true
          ? "A real provider's endpoint is never a target. Use the provider simulator."
          : cfg["mock"] === true
            ? "This connection answers in mock mode, so there is nothing to test."
            : "",
      warning:
        untrusted && !isLoopbackHost(target.host)
          ? "Dev mode: approval is refused unless this name is this machine (127.0.0.1)."
          : "",
    });
  }
  out.sort(
    (a, b) =>
      Number(!!a.blocked) - Number(!!b.blocked) ||
      Number(!!a.warning) - Number(!!b.warning) ||
      a.connection.localeCompare(b.connection),
  );
  return { suggestions: out, skipped, unreadable };
}

/** A name for a new record that says what and when. The person may change it. */
export function suggestedName(envLabel: string, now = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${envLabel} security test, ${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

// -- what happens next with one record ----------------------------------------------

export interface RecordNext {
  tone: Tone;
  icon: string;
  text: string;
  /** A place to go for the fix, or null. */
  action: "environments" | "users" | "copy" | "api" | null;
}

/** The one line under a record: what it waits for, or what it allows. */
export function recordNext(
  r: AuthRecord,
  p: Omit<PathInput, "records">,
): RecordNext {
  const env = p.environments.find((e) => e.name === r.environment);
  const admin = p.roles.includes("admin");
  if (r.state === "revoked" || r.state === "expired")
    return {
      tone: "neutral",
      icon: "copy",
      text:
        r.state === "expired"
          ? "Its window is over. Nothing starts under it. Copy it as a new draft to test again."
          : "Withdrawn for good. Copy it as a new draft if the test is still wanted.",
      action: "copy",
    };
  if (r.state === "not_yet_valid")
    return {
      tone: "warning",
      icon: "clock",
      text: `Approved. Runs may start from ${when(r.not_before)}.`,
      action: null,
    };
  if (r.state === "approved")
    return p.stopped
      ? {
          tone: "warning",
          icon: "stop",
          text: "Approved, but stop all is on. A person with the security role resumes first.",
          action: null,
        }
      : {
          tone: "success",
          icon: "play",
          text:
            `A run may start until ${when(r.not_after)}, by an admin or operator` +
            (p.untrusted ? "" : ` other than ${r.approved_by}`) +
            ". There is no Start button yet: see the call.",
          action: "api",
        };
  // a draft
  if (env && env.classification !== "test")
    return {
      tone: "warning",
      icon: "alert-circle",
      text:
        env.classification === "production"
          ? `Environment ${env.label} is production: this draft can never be approved.`
          : `Approval is refused until an admin marks ${env.label} as test on the Environments page.`,
      action:
        env.classification === "production" || !admin ? null : "environments",
    };
  if (!env)
    return {
      tone: "warning",
      icon: "alert-circle",
      text: `Environment ${r.environment} is not in the registry any more, so approval is refused.`,
      action: null,
    };
  const outside = r.targets.filter((t) => !isLoopbackHost(t.host));
  const devNote =
    p.untrusted && outside.length
      ? ` Dev mode refuses ${names(outside.map(targetLabel))} unless it is this machine.`
      : "";
  if (!p.roles.includes("security"))
    return {
      tone: "info",
      icon: "user",
      text:
        (p.untrusted
          ? "Waits for approval. You need the security role (an admin adds it on the Users page; then sign in again)."
          : "Waits for approval by a person with the security role who did not create it.") +
        devNote,
      action: p.untrusted && admin ? "users" : null,
    };
  if (!p.untrusted && r.created_by === p.username)
    return {
      tone: "info",
      icon: "user",
      text: "Waits for approval. You created it, so a second person with the security role approves.",
      action: null,
    };
  return {
    tone: "brand",
    icon: "check",
    text:
      "You can approve it. Read the hosts and the window first: they are frozen at approval." +
      devNote,
    action: null,
  };
}

/** The API call that starts a run under a record, for the row that shows it. */
export function startCall(base: string, recordId: string): string {
  return (
    `curl -X POST ${base}/security/runs \\\n` +
    `  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \\\n` +
    `  -d '{"record_id": "${recordId}", "scenario_ids": ["<a saved scenario id>"]}'`
  );
}

// -- runs and findings (ADR-0021 phase 2) --------------------------------------

/** A security run, as the store keeps it. */
export interface SecurityRun {
  id: string;
  kind: string;
  record_id: string;
  environment: string;
  target?: string;
  status: string; // running | passed | failed | stopped | error | cancelled
  started_by: string;
  started_at: string;
  ended_at: string | null;
  stop_reason: string | null;
}

export type FindingStatus = "open" | "fixed" | "accepted";
export type Severity = "critical" | "high" | "medium" | "low";

/** One weakness found (or cleared) on an environment. */
export interface Finding {
  id: string;
  check: string;
  case: string;
  environment: string;
  target: string;
  record_id: string;
  severity: Severity;
  status: FindingStatus;
  title: string;
  detail: Record<string, unknown>;
  fix: string;
  first_run: string;
  first_seen: string;
  last_run: string;
  last_seen: string;
  fixed_by_run: string | null;
  accepted_by: string | null;
  accepted_at: string | null;
  accept_reason: string | null;
  accept_until: string | null;
  content_hash: string;
}

/** The Go/No-Go over an environment's findings (report_service.security_gate). */
export interface SecurityGate {
  verdict: "GO" | "NO_GO";
  gates: { id: string; ok: boolean; detail: string }[];
  blocking: string[];
  counts: {
    total: number;
    open: number;
    accepted: number;
    expired: number;
    fixed: number;
    tampered: number;
  };
}

export interface FindingsResponse {
  findings: Finding[];
  counts: Record<string, number>;
  gate: SecurityGate;
}

/** A check in the catalog (GET /security/checks). */
export interface CheckInfo {
  id: string;
  title: string;
  severity: Severity;
  fix: string;
  control: string;
  pci: string[];
  built: boolean;
}

/** A saved scenario, offered by the Start form. */
export interface ScenarioInfo {
  id: string;
  name: string;
  description?: string;
}

const SEVERITY_RANK: Record<Severity, number> = {
  critical: 0,
  high: 1,
  medium: 2,
  low: 3,
};

export function severityRank(s: Severity): number {
  return SEVERITY_RANK[s] ?? 9;
}

/** The chip for a finding's status (the product's fixed status vocabulary). */
export function findingMeta(f: Finding): ChipMeta {
  if (f.status === "fixed")
    return {
      label: "Fixed",
      icon: "check",
      tone: "success",
      hint: `A later run proved the control is enforced (run ${f.fixed_by_run ?? "?"}).`,
    };
  if (f.status === "accepted")
    return {
      label: "Accepted",
      icon: "clock",
      tone: "warning",
      hint: `Risk accepted by ${f.accepted_by ?? "?"} until ${f.accept_until ?? "?"}.`,
    };
  return {
    label: "Open",
    icon: "alert-circle",
    tone:
      f.severity === "critical" || f.severity === "high" ? "danger" : "warning",
    hint: "The control did not hold. It blocks the Go/No-Go until fixed or accepted.",
  };
}

export function severityMeta(s: Severity): ChipMeta {
  const tone: Tone =
    s === "critical" || s === "high"
      ? "danger"
      : s === "medium"
        ? "warning"
        : "neutral";
  return { label: s, icon: "zap", tone, hint: `Severity: ${s}.` };
}

/** Field paths a finding's detail leaked at, or the failed controls, as text. */
export function findingEvidence(detail: Record<string, unknown>): string[] {
  const out: string[] = [];
  const leaked = detail["leaked_at"];
  if (Array.isArray(leaked))
    out.push(`Leaked at: ${leaked.map(String).join(", ")}`);
  const controls = detail["failed_controls"];
  if (Array.isArray(controls))
    out.push(
      `Control not met: ${controls
        .map((c) =>
          c && typeof c === "object"
            ? `${(c as Record<string, unknown>)["field"]} ${(c as Record<string, unknown>)["operator"]}`
            : String(c),
        )
        .join(", ")}`,
    );
  for (const [k, v] of Object.entries(detail)) {
    if (k === "leaked_at" || k === "failed_controls" || k === "note") continue;
    out.push(`${k}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`);
  }
  return out;
}
