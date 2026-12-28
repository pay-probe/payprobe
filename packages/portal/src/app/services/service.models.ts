/**
 * The service registry (ADR-0022): types and pure functions of the Services
 * page. A service record says who a system is. Its interfaces are the
 * connections that name it; the scenarios that cover it are derived by the
 * registry. Nothing here talks to the network.
 */
import { BadgeTone } from "../shared/ui/badge.component";
import { InterfaceContract } from "./contract.models";

export type ServiceTier = "critical" | "standard" | "low";
export type ServiceLifecycle = "planned" | "active" | "deprecated" | "retired";

export const TIERS: readonly {
  value: ServiceTier;
  label: string;
  hint: string;
}[] = [
  {
    value: "critical",
    label: "Critical",
    hint: "Payments stop when it is down.",
  },
  {
    value: "standard",
    label: "Standard",
    hint: "Important, with a workaround.",
  },
  { value: "low", label: "Low", hint: "Supporting or internal." },
];

export const LIFECYCLES: readonly {
  value: ServiceLifecycle;
  label: string;
  hint: string;
}[] = [
  {
    value: "planned",
    label: "Planned",
    hint: "Not deployed yet. Register it early to see its coverage gap.",
  },
  { value: "active", label: "Active", hint: "In use and tested." },
  {
    value: "deprecated",
    label: "Deprecated",
    hint: "Still running, being replaced.",
  },
  {
    value: "retired",
    label: "Retired",
    hint: "Switched off. Hidden from the list unless asked for.",
  },
];

export interface ServiceLink {
  label: string;
  url: string;
}

/** The build a caller declared is deployed in one environment (ADR-0022
 *  Decision 42). `set_by` and `set_at` say who declared it first, and when. */
export interface ServiceBuild {
  version: string;
  source: string;
  set_by: string;
  set_at: string | null;
}

/** A stored service, as the registry returns it. */
export interface ServiceRecord {
  name: string;
  title: string;
  description: string;
  owner: string;
  contact: string;
  tier: ServiceTier;
  lifecycle: ServiceLifecycle;
  tags: string[];
  links: ServiceLink[];
  depends_on: string[];
  created_at?: string | null;
  updated_at?: string | null;
  /** Declared build per environment. Written by the build routes only; a
   *  save of the record neither sends nor drops it. Absent from a registry
   *  older than builds (ADR-0022 phase 5). */
  builds?: Record<string, ServiceBuild>;
}

export interface ServiceSummary extends ServiceRecord {
  /** Outbound connections: PayProbe calls the service. */
  interfaces: number;
  /** Inbound connections: PayProbe listens in place of the service. */
  stand_ins: number;
  scenarios: number;
  /** How many of `scenarios` are requests: one step, an action. Absent from
   *  a registry older than the collection (ADR-0022 phase 3). */
  requests?: number;
  /** Operations of the contracts of its connections, and how many of them a
   *  request or a step already calls. Absent from a registry older than
   *  contracts (ADR-0022 phase 4). */
  operations?: number;
  operations_covered?: number;
  used_by: number;
}

export interface ServiceList {
  services: ServiceSummary[];
  total: number;
  unassigned_connections: number;
  owners: string[];
  tags: string[];
}

export interface EnvironmentAddress {
  environment: string;
  address: string;
  channel: string;
}

export interface ServiceInterface {
  connection: string;
  adapter: string;
  type: string;
  role: "interface" | "stand_in";
  description: string;
  disabled: boolean;
  default: boolean;
  address: string;
  channel: string;
  environments: EnvironmentAddress[];
  /** The contract uploaded for the connection, or null. Absent from a
   *  registry older than contracts (ADR-0022 phase 4). */
  contract?: InterfaceContract | null;
}

export interface ServiceScenario {
  id: string;
  name: string;
  test_class: string;
  project_id: string | null;
  tags: string[];
  via: "direct" | "call";
  connections: string[];
  /** A scenario of exactly one step, an action, is a request of the service
   *  (Decision 25). `target`, `action` and `checks` describe that step. */
  request?: boolean;
  target?: string | null;
  action?: string | null;
  checks?: number | null;
}

export interface ServiceRef {
  name: string;
  title: string;
  lifecycle: string;
}

export interface ServiceDetail extends ServiceRecord {
  interfaces: ServiceInterface[];
  scenarios: ServiceScenario[];
  depends_on_services: ServiceRef[];
  used_by: ServiceRef[];
}

/** The editable form. `tags` is the comma-separated text the user types. */
export interface ServiceDraft {
  name: string;
  title: string;
  description: string;
  owner: string;
  contact: string;
  tier: ServiceTier;
  lifecycle: ServiceLifecycle;
  tags: string;
  links: ServiceLink[];
  dependsOn: string[];
}

export type DraftField = keyof ServiceDraft;

/** The registry's rule for a name (`service_store.NAME_RE`). */
export const NAME_RE = /^[a-z0-9][a-z0-9-]{1,62}$/;

export const LIMITS = {
  title: 120,
  description: 4000,
  owner: 120,
  contact: 200,
  tags: 20,
  tag: 40,
  links: 20,
  dependsOn: 50,
} as const;

export function blankDraft(): ServiceDraft {
  return {
    name: "",
    title: "",
    description: "",
    owner: "",
    contact: "",
    tier: "standard",
    lifecycle: "active",
    tags: "",
    links: [],
    dependsOn: [],
  };
}

export function draftOf(s: ServiceRecord): ServiceDraft {
  return {
    name: s.name,
    title: s.title ?? "",
    description: s.description ?? "",
    owner: s.owner ?? "",
    contact: s.contact ?? "",
    tier: s.tier ?? "standard",
    lifecycle: s.lifecycle ?? "active",
    tags: (s.tags ?? []).join(", "),
    links: (s.links ?? []).map((l) => ({ ...l })),
    dependsOn: [...(s.depends_on ?? [])],
  };
}

/** A name the registry accepts, suggested from a title: "Card Switch (EU)"
 *  becomes "card-switch-eu". Empty when nothing usable is left. */
export function suggestName(title: string): string {
  const s = title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 63)
    .replace(/-+$/g, "");
  return s.length >= 2 ? s : "";
}

export function parseTags(text: string): string[] {
  const out: string[] = [];
  for (const raw of text.split(",")) {
    const t = raw.trim();
    if (t && !out.includes(t)) out.push(t);
  }
  return out;
}

/** The body `POST /services` and `PUT /services/{name}` take: the editable
 *  fields. No name, and no builds (the registry refuses them here). */
export type ServiceBody = Omit<
  ServiceRecord,
  "name" | "builds" | "created_at" | "updated_at"
>;

export function bodyOf(d: ServiceDraft): ServiceBody {
  return {
    title: d.title.trim(),
    description: d.description.trim(),
    owner: d.owner.trim(),
    contact: d.contact.trim(),
    tier: d.tier,
    lifecycle: d.lifecycle,
    tags: parseTags(d.tags),
    links: d.links
      .map((l) => ({ label: l.label.trim(), url: l.url.trim() }))
      .filter((l) => l.label || l.url),
    depends_on: [...d.dependsOn],
  };
}

/** Why a link is refused, or "" (mirrors `ServiceLink` in the registry). */
export function linkProblem(l: ServiceLink): string {
  const label = l.label.trim();
  const url = l.url.trim();
  if (!label && !url) return "";
  if (!label) return "Give the link a label.";
  if (!url) return "Give the link a URL.";
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return "Not a valid URL.";
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:")
    return "Only http and https links are accepted.";
  if (parsed.username || parsed.password)
    return "Remove the user and password from the URL: a service record holds no credential.";
  return "";
}

/** Everything that stops a save, one sentence each. Empty = can save. */
export function draftProblems(
  d: ServiceDraft,
  isNew: boolean,
  existingNames: readonly string[],
): string[] {
  const out: string[] = [];
  if (isNew) {
    if (!d.name.trim()) out.push("Give the service a name.");
    else if (!NAME_RE.test(d.name))
      out.push(
        "The name is lower-case letters, digits and '-', 2 to 63 characters, starting with a letter or digit.",
      );
    else if (existingNames.includes(d.name))
      out.push(`A service named "${d.name}" is already registered.`);
  }
  if (d.title.length > LIMITS.title)
    out.push(`The title is ${LIMITS.title} characters at most.`);
  if (d.description.length > LIMITS.description)
    out.push(`The description is ${LIMITS.description} characters at most.`);
  if (d.owner.length > LIMITS.owner)
    out.push(`The owner is ${LIMITS.owner} characters at most.`);
  if (d.contact.length > LIMITS.contact)
    out.push(`The contact is ${LIMITS.contact} characters at most.`);
  const tags = parseTags(d.tags);
  if (tags.length > LIMITS.tags)
    out.push(`A service has ${LIMITS.tags} tags at most.`);
  if (tags.some((t) => t.length > LIMITS.tag))
    out.push(`A tag is ${LIMITS.tag} characters at most.`);
  if (d.links.length > LIMITS.links)
    out.push(`A service has ${LIMITS.links} links at most.`);
  d.links.forEach((l, i) => {
    const p = linkProblem(l);
    if (p) out.push(`Link ${i + 1}: ${p}`);
  });
  if (d.dependsOn.length > LIMITS.dependsOn)
    out.push(`A service depends on ${LIMITS.dependsOn} services at most.`);
  if (d.dependsOn.includes(d.name))
    out.push("A service cannot depend on itself.");
  return out;
}

/** Stable text of a draft, for "unsaved changes". */
export function snapshot(d: ServiceDraft | null): string {
  return d ? JSON.stringify({ ...bodyOf(d), name: d.name }) : "";
}

/** The fields whose value differs from the saved one. */
export function changedFields(
  d: ServiceDraft,
  saved: ServiceDraft,
): Set<DraftField> {
  const a = { ...bodyOf(d), name: d.name } as Record<string, unknown>;
  const b = { ...bodyOf(saved), name: saved.name } as Record<string, unknown>;
  const map: Record<string, DraftField> = { depends_on: "dependsOn" };
  const out = new Set<DraftField>();
  for (const key of Object.keys(a)) {
    if (JSON.stringify(a[key]) !== JSON.stringify(b[key]))
      out.add((map[key] ?? key) as DraftField);
  }
  return out;
}

// -- the status vocabulary of the page ---------------------------------------

export function lifecycleTone(l: string): BadgeTone {
  switch (l) {
    case "active":
      return "success";
    case "planned":
      return "info";
    case "deprecated":
      return "warning";
    default:
      return "neutral";
  }
}

export function tierTone(t: string): BadgeTone {
  return t === "critical" ? "danger" : t === "standard" ? "brand" : "neutral";
}

export function label(
  list: readonly { value: string; label: string }[],
  value: string,
): string {
  return list.find((x) => x.value === value)?.label ?? value;
}

/** What a list row should warn about: the gaps a test manager looks for. */
export function gaps(s: ServiceSummary): string[] {
  const out: string[] = [];
  if (s.lifecycle === "retired") return out;
  if (s.interfaces + s.stand_ins === 0) out.push("no connection");
  if (s.scenarios === 0) out.push("no scenario");
  const open = (s.operations ?? 0) - (s.operations_covered ?? 0);
  if (open > 0)
    out.push(`${open} ${open === 1 ? "operation" : "operations"} not called`);
  return out;
}

const TYPE_LABELS: Record<string, string> = {
  "tcp/iso8583": "ISO 8583",
  "tcp/header_echo": "HSM host commands",
  payshield: "payShield",
  hsm_client: "payShield",
  http: "REST",
  grpc: "gRPC",
  nats: "NATS",
  kafka: "Kafka",
  db_probe_core: "DB probe",
  db_probe_switch: "DB probe",
};
const TYPE_ICONS: Record<string, string> = {
  "tcp/iso8583": "network",
  "tcp/header_echo": "lock",
  payshield: "lock",
  hsm_client: "lock",
  http: "globe",
  grpc: "cpu",
  nats: "message",
  kafka: "message",
  db_probe_core: "database",
  db_probe_switch: "database",
};

export function typeLabel(type: string): string {
  return TYPE_LABELS[type] ?? type;
}
export function typeIcon(type: string): string {
  return TYPE_ICONS[type] ?? "plug";
}

/** "3d ago" for a timestamp; "" when it cannot be read. */
export function ago(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "";
  const ms = now - new Date(iso).getTime();
  if (!Number.isFinite(ms) || ms < 0) return "";
  const m = Math.floor(ms / 60000);
  if (m < 1) return "just now";
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ago`;
  return `${Math.floor(h / 24)}d ago`;
}

// -- the status board (orchestrator `/services/status`, Decision 15) ---------

/** Worst last, as the orchestrator orders them (`run_store.SERVICE_VERDICTS`). */
export const VERDICTS = ["passed", "blocked", "error", "failed"] as const;
export type ServiceVerdict = (typeof VERDICTS)[number];

/** One row of the board: the run that finished last in one environment and
 *  reached the service. */
export interface ServiceStatusRow {
  service: string;
  environment: string;
  run_id: string;
  verdict: string;
  finished_at: string | null;
  /** The build that run judged (Decision 48). Null when it declared none.
   *  Absent from an orchestrator older than builds. */
  build?: string | null;
}

/** The services a run reached, as the run record stamps them. */
export type RunServices = Record<string, { scenario_ids?: string[] }>;

/** The board grouped by service name, environments in name order. */
export function statusByService(
  rows: readonly ServiceStatusRow[],
): Map<string, ServiceStatusRow[]> {
  const out = new Map<string, ServiceStatusRow[]>();
  for (const r of rows) {
    const list = out.get(r.service);
    if (list) list.push(r);
    else out.set(r.service, [r]);
  }
  for (const list of out.values())
    list.sort((a, b) => a.environment.localeCompare(b.environment));
  return out;
}

/** How bad a verdict is: 0 for passed, higher is worse. A verdict this page
 *  does not know ranks with `error`, the way the orchestrator files one. */
export function verdictRank(v: string): number {
  const i = (VERDICTS as readonly string[]).indexOf(v);
  return i < 0 ? VERDICTS.indexOf("error") : i;
}

export function verdictTone(v: string): BadgeTone {
  switch (v) {
    case "passed":
      return "success";
    case "blocked":
      return "warning";
    default:
      return "danger";
  }
}

export function verdictIcon(v: string): string {
  switch (v) {
    case "passed":
      return "check-circle";
    case "blocked":
      return "minus";
    case "failed":
      return "x";
    default:
      return "alert-circle";
  }
}

/** What a verdict means, for a tooltip. */
export function verdictHint(v: string): string {
  switch (v) {
    case "passed":
      return "every scenario that reached the service passed";
    case "blocked":
      return "a scenario that reaches the service did not run: a component it needs was unhealthy";
    case "failed":
      return "a scenario that reached the service failed";
    default:
      return "a scenario that reaches the service ended in an error";
  }
}

/** The tooltip of one chip: "uat: failed 3h ago. A scenario ... Run 1a2b3c4d."
 *  With the build declared for that environment, it also says which build
 *  the verdict is about. */
export function statusTitle(
  r: ServiceStatusRow,
  now = Date.now(),
  declared?: ServiceBuild,
): string {
  const when = ago(r.finished_at, now);
  let text =
    `${r.environment}: ${r.verdict}${when ? " " + when : ""}. ` +
    `Last run that reached the service: ${verdictHint(r.verdict)}. ` +
    `Run ${r.run_id.slice(0, 8)}.`;
  if (r.build) text += ` It judged build ${r.build}.`;
  if (buildState(declared, r) === "untested")
    text += ` Build ${declared?.version} is declared now and no run has judged it.`;
  return text;
}

// -- builds (Decisions 42, 43, 48) ---------------------------------------------

/** How the declared build of one environment relates to the last verdict:
 *  `none` no build is declared; `tested` the last run judged this build;
 *  `untested` a build is declared and the last run judged another one, none,
 *  or no run reached the service there; `unknown` the orchestrator is older
 *  than builds and does not say what its run judged. */
export type BuildState = "none" | "tested" | "untested" | "unknown";

export function buildState(
  declared: ServiceBuild | undefined | null,
  row: ServiceStatusRow | undefined | null,
): BuildState {
  if (!declared?.version) return "none";
  if (!row) return "untested";
  if (row.build === undefined) return "unknown";
  return row.build === declared.version ? "tested" : "untested";
}

export function buildStateLabel(state: BuildState, hasRun: boolean): string {
  switch (state) {
    case "tested":
      return "Tested";
    case "untested":
      return hasRun ? "Not tested yet" : "No run yet";
    case "unknown":
      return "Unknown";
    default:
      return "No build declared";
  }
}

export function buildStateTone(state: BuildState): BadgeTone {
  switch (state) {
    case "tested":
      return "success";
    case "untested":
      return "warning";
    default:
      return "neutral";
  }
}

/** One line of the Builds panel: an environment with what is declared for
 *  it and the last result filed there. */
export interface BuildRow {
  environment: string;
  declared: ServiceBuild | null;
  row: ServiceStatusRow | null;
  state: BuildState;
  /** The environment is not in the registry any more (renamed or deleted):
   *  the build can only be cleared. */
  stale: boolean;
}

/** Every environment that holds a declared build or a filed result, in name
 *  order. `registered` is the registry's environment names, or null while
 *  they are not known (then nothing is called stale). */
export function buildRows(
  builds: Record<string, ServiceBuild> | undefined,
  status: readonly ServiceStatusRow[],
  registered: readonly string[] | null,
): BuildRow[] {
  const byEnv = new Map(status.map((r) => [r.environment, r]));
  const names = new Set([...Object.keys(builds ?? {}), ...byEnv.keys()]);
  return [...names].sort().map((environment) => {
    const declared = builds?.[environment] ?? null;
    const row = byEnv.get(environment) ?? null;
    return {
      environment,
      declared,
      row,
      state: buildState(declared, row),
      stale:
        !!declared && registered !== null && !registered.includes(environment),
    };
  });
}

/** How many environments hold a declared build no run has judged. */
export function untestedBuilds(
  builds: Record<string, ServiceBuild> | undefined,
  status: readonly ServiceStatusRow[],
): number {
  return buildRows(builds, status, null).filter((r) => r.state === "untested")
    .length;
}

export const BUILD_TEXT_MAX = 200;

/** Why a build is refused, one sentence each (mirrors `BuildDraft`). */
export function buildProblems(version: string, source: string): string[] {
  const out: string[] = [];
  const v = version.trim();
  const s = source.trim();
  if (!v) out.push("Give the version: a tag, a number or a commit.");
  if (v.length > BUILD_TEXT_MAX)
    out.push(`The version is ${BUILD_TEXT_MAX} characters at most.`);
  if (s.length > BUILD_TEXT_MAX)
    out.push(`The source is ${BUILD_TEXT_MAX} characters at most.`);
  if (/[\u0000-\u001f\u007f]/.test(v) || /[\u0000-\u001f\u007f]/.test(s))
    out.push("One line of text: no line break or control character.");
  if (s.includes("://")) {
    try {
      const u = new URL(s);
      if (u.username || u.password)
        out.push(
          "Remove the user and password from the source URL: a service record holds no credential.",
        );
    } catch {
      // not a URL after all: it is kept as text
    }
  }
  return out;
}

// -- impact (Decision 46) ---------------------------------------------------------

export interface ImpactService {
  name: string;
  title: string;
  lifecycle: string;
  tier: string;
  /** Hops over "used by" from the changed service; 0 is the service itself. */
  depth: number;
  /** The service it was reached from. */
  through: string;
  scenarios: number;
}

export interface ImpactScenario {
  id: string;
  name: string;
  test_class: string;
  project_id: string | null;
  services: string[];
  via: "direct" | "call";
  request: boolean;
}

export interface ServiceImpact {
  service: string;
  depth: number;
  truncated: boolean;
  services: ImpactService[];
  scenarios: ImpactScenario[];
}

/** The services that depend on the changed one (everything past depth 0). */
export function dependents(impact: ServiceImpact): ImpactService[] {
  return impact.services.filter((s) => s.depth > 0);
}

/** "2 services depend on it, 1 of them through another. 7 scenarios cover
 *  them and this service." */
export function impactSentence(impact: ServiceImpact): string {
  const deps = dependents(impact);
  const n = impact.scenarios.length;
  const covers = `${n} ${n === 1 ? "scenario or request covers" : "scenarios and requests cover"}`;
  if (!deps.length) return `No registered service depends on it. ${covers} it.`;
  const indirect = deps.filter((s) => s.depth > 1).length;
  const head =
    `${deps.length} ${deps.length === 1 ? "service depends" : "services depend"} on it` +
    (indirect ? `, ${indirect} of them through another` : "");
  return `${head}. ${covers} this service and ${deps.length === 1 ? "it" : "them"}.`;
}

/** Dependents with no scenario: a change here reaches them untested. */
export function uncoveredDependents(impact: ServiceImpact): ImpactService[] {
  return dependents(impact).filter(
    (s) => s.scenarios === 0 && s.lifecycle !== "retired",
  );
}

/** The chips a narrow row has room for, worst first so that a failure is
 *  never the one left out, and how many are not shown. */
export function compactStatus(
  rows: readonly ServiceStatusRow[],
  max: number,
): { shown: ServiceStatusRow[]; hidden: number } {
  const sorted = [...rows].sort(
    (a, b) =>
      verdictRank(b.verdict) - verdictRank(a.verdict) ||
      a.environment.localeCompare(b.environment),
  );
  return {
    shown: sorted.slice(0, max),
    hidden: Math.max(0, sorted.length - max),
  };
}

/** Why "Run" is not offered for a service, or "". */
export function runBlocker(
  scenarios: number,
  environments: readonly unknown[] | null,
  environment: string,
): string {
  if (scenarios === 0)
    return "No request or scenario covers this service, so there is nothing to run.";
  if (environments === null) return "Loading the environments.";
  if (!environments.length)
    return "The orchestrator lists no environment to run against.";
  if (!environment) return "Pick the environment to run against.";
  return "";
}

export interface ListFilter {
  query: string;
  owner: string;
  tier: string;
  lifecycle: string;
  tag: string;
  showRetired: boolean;
}

export function blankFilter(): ListFilter {
  return {
    query: "",
    owner: "",
    tier: "",
    lifecycle: "",
    tag: "",
    showRetired: false,
  };
}

export function filterActive(f: ListFilter): boolean {
  return !!(f.query.trim() || f.owner || f.tier || f.lifecycle || f.tag);
}

/** The list as the filters leave it. Retired services are hidden unless the
 *  user asks for them, by the switch or by the lifecycle filter itself. */
export function applyFilter(
  services: readonly ServiceSummary[],
  f: ListFilter,
): ServiceSummary[] {
  const words = f.query.toLowerCase().split(/\s+/).filter(Boolean);
  return services.filter((s) => {
    if (
      s.lifecycle === "retired" &&
      !f.showRetired &&
      f.lifecycle !== "retired"
    )
      return false;
    if (f.owner && s.owner !== f.owner) return false;
    if (f.tier && s.tier !== f.tier) return false;
    if (f.lifecycle && s.lifecycle !== f.lifecycle) return false;
    if (f.tag && !s.tags.includes(f.tag)) return false;
    if (!words.length) return true;
    const hay = [s.name, s.title, s.description, s.owner, s.contact, ...s.tags]
      .join(" ")
      .toLowerCase();
    return words.every((w) => hay.includes(w));
  });
}
