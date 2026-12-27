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

export type SecurityTab = "overview" | "authorisations" | "audit";

export const TAB_ORDER: SecurityTab[] = ["overview", "authorisations", "audit"];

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
