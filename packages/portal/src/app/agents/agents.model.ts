import {
  AgentMode,
  AgentTrigger,
  DefinitionStatus,
  DefinitionSummary,
  HeartbeatStatus,
  RegistryCatalog,
  RunStatus,
  VersionStatus,
  WorkflowNode,
  WorkflowSpec,
  WorkflowTrigger,
} from "../shared/agent-hub-api.service";

/**
 * Agents page model: the status vocabulary (one place for every chip's label,
 * icon, tone and tooltip) and the pure functions the views share. No Angular,
 * no HTTP: everything here is a function of its arguments.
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

// -- tabs ----------------------------------------------------------------------

export type AgentsTab = "agents" | "workflows" | "approvals" | "activity";

export const TAB_ORDER: AgentsTab[] = [
  "agents",
  "workflows",
  "approvals",
  "activity",
];

export const TAB_META: Record<
  AgentsTab,
  { label: string; icon: string; what: string }
> = {
  agents: {
    label: "Agents",
    icon: "bot",
    what: "What each agent may do",
  },
  workflows: {
    label: "Workflows",
    icon: "branch",
    what: "Steps, gates, platform runs",
  },
  approvals: {
    label: "Approvals",
    icon: "inbox",
    what: "Runs waiting for a human",
  },
  activity: {
    label: "Activity",
    icon: "pulse",
    what: "Every wake and run, newest first",
  },
};

export function tabOf(param: string | null | undefined): AgentsTab {
  return (TAB_ORDER as string[]).includes(param ?? "")
    ? (param as AgentsTab)
    : "agents";
}

/** The router commands for a tab (`/agents` is the Agents tab itself). */
export function tabLink(tab: AgentsTab): string[] {
  return tab === "agents" ? ["/agents"] : ["/agents", tab];
}

// -- vocabulary ----------------------------------------------------------------

export const MODE_META: Record<AgentMode, ChipMeta> = {
  advisor: {
    label: "advisor",
    icon: "eye",
    tone: "info",
    hint: "Reads only. It answers with findings and changes nothing.",
  },
  plan: {
    label: "plan",
    icon: "clipboard",
    tone: "brand",
    hint: "Proposes exact write calls. Nothing changes until a human applies the plan.",
  },
  full: {
    label: "full",
    icon: "zap",
    tone: "danger",
    hint: "Executes journalled writes inside its write scope. Needs a human behind the wake or an approved gate.",
  },
};

export const DEFINITION_STATUS_META: Record<DefinitionStatus, ChipMeta> = {
  active: {
    label: "active",
    icon: "check-circle",
    tone: "success",
    hint: "A published version is live. Wakes and workflow runs use it.",
  },
  draft: {
    label: "draft",
    icon: "pencil",
    tone: "warning",
    hint: "Nothing is published yet. It cannot run until a version is published.",
  },
  retired: {
    label: "retired",
    icon: "x",
    tone: "neutral",
    hint: "Retired. No new run resolves it and no version can be added.",
  },
};

export const VERSION_STATUS_META: Record<VersionStatus, ChipMeta> = {
  active: {
    label: "active",
    icon: "check-circle",
    tone: "success",
    hint: "The version every wake and run uses today.",
  },
  draft: {
    label: "draft",
    icon: "pencil",
    tone: "warning",
    hint: "Editable. Publish it to make it the active version.",
  },
  superseded: {
    label: "superseded",
    icon: "clock",
    tone: "neutral",
    hint: "Was active before a newer version was published. Kept for provenance.",
  },
  retired: {
    label: "retired",
    icon: "x",
    tone: "neutral",
    hint: "Retired with its definition.",
  },
};

const ACTIVITY_META: Record<HeartbeatStatus | RunStatus, ChipMeta> = {
  running: {
    label: "running",
    icon: "pulse",
    tone: "info",
    hint: "In progress right now.",
  },
  waiting: {
    label: "waiting for approval",
    icon: "inbox",
    tone: "warning",
    hint: "Parked at an approval node. A human decides in Approvals.",
  },
  done: {
    label: "done",
    icon: "check-circle",
    tone: "success",
    hint: "Finished and left a result.",
  },
  failed: {
    label: "failed",
    icon: "alert-circle",
    tone: "danger",
    hint: "Ended with an error. Open it to read the reason.",
  },
  rejected: {
    label: "rejected",
    icon: "x",
    tone: "danger",
    hint: "A human rejected the gate, so the run ended.",
  },
  cancelled: {
    label: "cancelled",
    icon: "stop",
    tone: "neutral",
    hint: "Stopped by a person before it finished.",
  },
  timed_out: {
    label: "timed out",
    icon: "clock",
    tone: "warning",
    hint: "Hit its wall clock limit.",
  },
  budget_exceeded: {
    label: "budget exceeded",
    icon: "alert-circle",
    tone: "warning",
    hint: "The token budget or a per-wake limit was spent.",
  },
  quota_exceeded: {
    label: "quota exceeded",
    icon: "alert-circle",
    tone: "warning",
    hint: "The hub-wide limit on running heartbeats was reached.",
  },
  paused: {
    label: "paused",
    icon: "pause",
    tone: "neutral",
    hint: "Refused because all agents were paused.",
  },
};

const UNKNOWN_ACTIVITY: ChipMeta = {
  label: "unknown",
  icon: "help",
  tone: "neutral",
  hint: "A status this page does not know.",
};

export function activityMeta(status: string): ChipMeta {
  return (
    (ACTIVITY_META as Record<string, ChipMeta>)[status] ?? {
      ...UNKNOWN_ACTIVITY,
      label: status || "unknown",
    }
  );
}

/** Statuses an operator should look at (the Activity tab's "Problems" filter). */
export function isProblem(status: string): boolean {
  const tone = activityMeta(status).tone;
  return (
    tone === "danger" || status === "timed_out" || status.endsWith("_exceeded")
  );
}

// -- triggers ------------------------------------------------------------------

/** A length of time in words: "15 min", "2 h", "45 s", "1 day". */
export function spanLabel(sec: number): string {
  if (sec > 0 && sec % 86_400 === 0) return plural(sec / 86_400, "day");
  if (sec > 0 && sec % 3_600 === 0) return `${sec / 3_600} h`;
  if (sec > 0 && sec % 60 === 0) return `${sec / 60} min`;
  return `${sec} s`;
}

/** "every 15 min", "every 2 h", "every 45 s". */
export function everyLabel(sec: number): string {
  return `every ${spanLabel(sec)}`;
}

export function triggerMeta(t: AgentTrigger | WorkflowTrigger): ChipMeta {
  switch (t.kind) {
    case "schedule":
      return {
        label: t.interval_sec
          ? everyLabel(t.interval_sec)
          : t.daily_at
            ? `daily ${t.daily_at} UTC`
            : "schedule",
        icon: "clock",
        tone: "info",
        hint: "Starts by itself on this schedule, unattended. Nothing is scheduled while agents are paused.",
      };
    case "event":
      return {
        label: `on ${t.event || "event"}`,
        icon: "zap",
        tone: "info",
        hint: "Starts by itself when the platform reports this event.",
      };
    case "mcp":
      return {
        label: "MCP",
        icon: "plug",
        tone: "neutral",
        hint: "An MCP client may start it.",
      };
    case "webhook":
      return {
        label: "webhook",
        icon: "globe",
        tone: "neutral",
        hint: "A signed inbound webhook may start it.",
      };
    default:
      return {
        label: "manual",
        icon: "user",
        tone: "neutral",
        hint: "A person starts it from this page.",
      };
  }
}

/** True when something starts it without a person (schedule or event). */
export function isUnattended(
  triggers: (AgentTrigger | WorkflowTrigger)[] | undefined,
): boolean {
  return (triggers ?? []).some(
    (t) => t.kind === "schedule" || t.kind === "event",
  );
}

/**
 * Who or what started a wake or a workflow run, from its `invoked_by`:
 * "its schedule", "event run.failed", or the person's name.
 */
export function startedBy(invokedBy: string | null | undefined): string {
  const by = (invokedBy ?? "").trim();
  if (!by) return "unknown";
  if (by === "scheduler") return "its schedule";
  if (by.startsWith("event:")) return `event ${by.slice(6)}`;
  return by;
}

// -- time ----------------------------------------------------------------------

export function plural(n: number, unit: string): string {
  return `${n} ${unit}${n === 1 ? "" : "s"}`;
}

/** "just now", "4 min ago", "3 h ago", "2 days ago"; "" for no date. */
export function ago(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "";
  const s = Math.max(0, Math.round((now - t) / 1000));
  if (s < 45) return "just now";
  if (s < 3_600) return `${Math.max(1, Math.round(s / 60))} min ago`;
  if (s < 86_400) return `${Math.round(s / 3_600)} h ago`;
  return `${plural(Math.round(s / 86_400), "day")} ago`;
}

/** "850 ms", "12 s", "3 min 20 s", "1 h 05 min"; "" while it is still open. */
export function took(
  start: string | null | undefined,
  end: string | null | undefined,
): string {
  if (!start || !end) return "";
  const ms = Date.parse(end) - Date.parse(start);
  if (Number.isNaN(ms) || ms < 0) return "";
  if (ms < 1_000) return `${ms} ms`;
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  if (s < 3_600)
    return s % 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s / 60} min`;
  return `${Math.floor(s / 3_600)} h ${String(Math.floor((s % 3_600) / 60)).padStart(2, "0")} min`;
}

/** 1234 → "1.2k", 2500000 → "2.5M". */
export function compact(n: number): string {
  if (n >= 1_000_000)
    return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1).replace(/\.0$/, "")}k`;
  return String(n);
}

// -- activity ------------------------------------------------------------------

/** What the page knows about one definition's recent runs. */
export interface CardActivity {
  /** Newest first, at most five: the dots on a card. */
  recent: { status: string; at: string }[];
  running: number;
  /** workflows only: runs parked at an approval */
  waiting: number;
}

export interface ActivityRow {
  name: string;
  status: string;
  started_at: string;
}

/** Group newest-first rows by definition name. */
export function activityByName(rows: ActivityRow[]): Map<string, CardActivity> {
  const out = new Map<string, CardActivity>();
  for (const r of rows) {
    let a = out.get(r.name);
    if (!a) out.set(r.name, (a = { recent: [], running: 0, waiting: 0 }));
    if (a.recent.length < 5)
      a.recent.push({ status: r.status, at: r.started_at });
    if (r.status === "running") a.running += 1;
    if (r.status === "waiting") a.waiting += 1;
  }
  return out;
}

// -- list ----------------------------------------------------------------------

export type StatusFilter = "all" | DefinitionStatus;

export function matchesFilter(
  d: DefinitionSummary,
  query: string,
  status: StatusFilter,
): boolean {
  if (status !== "all" && d.status !== status) return false;
  const q = query.trim().toLowerCase();
  if (!q) return true;
  const hay = [
    d.name,
    d.role ?? "",
    d.mode ?? "",
    d.owner ?? "",
    ...(d.tools ?? []),
    ...(d.triggers ?? []).map((t) => `${t.kind} ${t.event ?? ""}`),
    ...(d.nodes ?? []).map((n) => `${n.id} ${n.type}`),
  ]
    .join(" ")
    .toLowerCase();
  return q.split(/\s+/).every((word) => hay.includes(word));
}

/** A draft newer than what is live: the card and the detail both flag it. */
export function hasWaitingDraft(d: DefinitionSummary): boolean {
  return (
    d.latest_status === "draft" &&
    d.active_version != null &&
    d.latest_version != null &&
    d.latest_version > d.active_version
  );
}

export interface TierCount {
  read: string[];
  write: string[];
  execute: string[];
  /** in the allowlist but not in the tool catalog */
  unknown: string[];
}

export function toolsByTier(
  tools: string[] | undefined,
  catalog: RegistryCatalog | null,
): TierCount {
  const tier = new Map((catalog?.tools ?? []).map((t) => [t.name, t.tier]));
  const out: TierCount = { read: [], write: [], execute: [], unknown: [] };
  for (const t of tools ?? []) {
    const k = tier.get(t);
    (k ? out[k] : catalog ? out.unknown : out.read).push(t);
  }
  return out;
}

// -- workflow outline ----------------------------------------------------------

export const NODE_META: Record<WorkflowNode["type"], ChipMeta> = {
  agent_task: {
    label: "agent task",
    icon: "bot",
    tone: "brand",
    hint: "Wakes an agent and waits for its answer.",
  },
  tool: {
    label: "tool call",
    icon: "terminal",
    tone: "info",
    hint: "Calls one toolkit tool directly, without a model.",
  },
  condition: {
    label: "condition",
    icon: "branch",
    tone: "neutral",
    hint: "Branches on an expression: true or false.",
  },
  approval: {
    label: "human gate",
    icon: "shield",
    tone: "warning",
    hint: "Parks the run until a person approves or rejects.",
  },
  parallel: {
    label: "parallel",
    icon: "layers",
    tone: "neutral",
    hint: "Fans out to every outgoing edge.",
  },
  join: {
    label: "join",
    icon: "layers",
    tone: "neutral",
    hint: "Waits for the branches above it.",
  },
  run: {
    label: "platform run",
    icon: "play",
    tone: "success",
    hint: "Starts a scenario run or a load run and hands the verdict on.",
  },
};

export function nodeMeta(type: string): ChipMeta {
  return (
    (NODE_META as Record<string, ChipMeta>)[type] ?? {
      label: type || "node",
      icon: "help",
      tone: "neutral",
      hint: "A node type this page does not know.",
    }
  );
}

export interface OutlineStep {
  node: WorkflowNode;
  meta: ChipMeta;
  /** What the step does, in words: "agent observer", "approval by admin". */
  title: string;
  /** The one detail worth reading without opening the JSON. */
  detail: string;
  /** Outgoing edges: where it goes next, and on which outcome. */
  out: { to: string; when: string | null }[];
}

function stepTitle(n: WorkflowNode): string {
  switch (n.type) {
    case "agent_task":
      return `agent ${n.agent ?? "?"}`;
    case "tool":
      return `tool ${n.tool ?? "?"}`;
    case "approval":
      return `approval by ${(n.roles ?? []).join(", ") || "admin"}`;
    case "run":
      return n.kind === "load_run" ? "load run" : "scenario run";
    case "condition":
      return "condition";
    default:
      return n.type;
  }
}

function stepDetail(n: WorkflowNode): string {
  switch (n.type) {
    case "agent_task": {
      const bits = [
        n.mode ? `mode ${n.mode}` : "",
        n.environment ? `environment ${n.environment}` : "",
        n.reviews ? `reviews ${n.reviews}` : "",
      ];
      return bits.filter(Boolean).join(" · ");
    }
    case "tool":
      return n.environment ? `write scope ${n.environment}` : "";
    case "condition":
      return n.expr ?? "";
    case "approval": {
      const t = n["timeout_s"];
      return typeof t === "number" ? `expires after ${spanLabel(t)}` : "";
    }
    case "run": {
      const r = (n.request ?? {}) as Record<string, unknown>;
      const env = r["environment_name"];
      return typeof env === "string" ? `on ${env}` : "";
    }
    default:
      return "";
  }
}

/**
 * The workflow as an ordered list of steps (callers first), with each step's
 * outgoing edges. Read-only: this is a way to read a spec, not to author one.
 * A cycle or a dangling edge never throws; such nodes keep spec order.
 */
export function workflowOutline(spec: WorkflowSpec | null): OutlineStep[] {
  const nodes = (spec?.nodes ?? []).filter(
    (n) => n && typeof n.id === "string",
  );
  const edges = (spec?.edges ?? []).filter((e) => e && e.from && e.to);
  const ids = new Set(nodes.map((n) => n.id));
  const indeg = new Map(nodes.map((n) => [n.id, 0]));
  for (const e of edges)
    if (ids.has(e.from) && ids.has(e.to))
      indeg.set(e.to, (indeg.get(e.to) ?? 0) + 1);

  const order: WorkflowNode[] = [];
  const left = [...nodes];
  while (left.length) {
    // spec order among the ready ones keeps the outline stable between polls
    let i = left.findIndex((n) => (indeg.get(n.id) ?? 0) <= 0);
    if (i < 0) i = 0; // a cycle: take the next in spec order
    const [n] = left.splice(i, 1);
    order.push(n);
    for (const e of edges)
      if (e.from === n.id && indeg.has(e.to))
        indeg.set(e.to, (indeg.get(e.to) ?? 0) - 1);
  }
  return order.map((node) => ({
    node,
    meta: nodeMeta(node.type),
    title: stepTitle(node),
    detail: stepDetail(node),
    out: edges
      .filter((e) => e.from === node.id)
      .map((e) => ({ to: e.to, when: e.when ?? null })),
  }));
}

/** "5 steps · 1 gate · 1 platform run" from the list's node summary. */
export function nodeCountLine(nodes: { type: string }[] | undefined): string {
  if (!nodes?.length) return "";
  const gates = nodes.filter((n) => n.type === "approval").length;
  const runs = nodes.filter((n) => n.type === "run").length;
  return [
    plural(nodes.length, "step"),
    gates ? plural(gates, "gate") : "no gate",
    runs ? plural(runs, "platform run") : "",
  ]
    .filter(Boolean)
    .join(" · ");
}
