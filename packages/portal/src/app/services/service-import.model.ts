import { BadgeTone } from "../shared/ui/badge.component";

/**
 * Many services in one file (ADR-0022 phase 6, Decisions 51 to 58): the
 * shapes `POST /services/import` answers and the pure rules of the import
 * wizard. The registry decides what an entry means; this file only reads its
 * answer and says it in words.
 */

export const IMPORT_KIND = "payprobe.services";
export const IMPORT_VERSION = 1;
/** Mirrors `service_import.MAX_ENTRIES`. */
export const IMPORT_MAX_ENTRIES = 500;
/** The registry's request limit (`MAX_BODY_BYTES`, 1 MiB by default). */
export const IMPORT_MAX_BYTES = 1024 * 1024;

export const IMPORT_STEPS = ["File", "Review", "Import"] as const;

export type ImportAction =
  | "create"
  | "replace"
  | "skip"
  | "unchanged"
  | "conflict"
  | "invalid";
export type OnConflict = "fail" | "skip" | "replace";

export interface ImportProblem {
  field: string;
  message: string;
}
export interface ImportEntry {
  /** Position in the file's `services` list, from 0. */
  index: number;
  name: string;
  action: ImportAction;
  changes: string[];
  problems: ImportProblem[];
}
export interface ImportResult {
  applied: boolean;
  dry_run: boolean;
  on_conflict: OnConflict;
  total: number;
  counts: Record<ImportAction, number>;
  blocked: number;
  entries: ImportEntry[];
}

export interface ActionInfo {
  key: ImportAction;
  /** On a chip and in a row: what happens to the entry. */
  label: string;
  tone: BadgeTone;
  icon: string;
  /** One sentence for the tooltip. */
  hint: string;
}

/** In the order a reader needs them: what stops the import first. */
export const ACTIONS: readonly ActionInfo[] = [
  {
    key: "invalid",
    label: "Refused",
    tone: "danger",
    icon: "x",
    hint: "The entry breaks a rule of a service record. It stops the whole import.",
  },
  {
    key: "conflict",
    label: "Conflict",
    tone: "warning",
    icon: "alert-circle",
    hint: "The name is registered with other fields. It stops the whole import until you choose to keep or replace.",
  },
  {
    key: "create",
    label: "New",
    tone: "success",
    icon: "plus",
    hint: "The service is not registered yet. The import creates it.",
  },
  {
    key: "replace",
    label: "Replace",
    tone: "brand",
    icon: "pencil",
    hint: "The name is registered. The import overwrites its fields; its builds and its connections stay.",
  },
  {
    key: "skip",
    label: "Kept",
    tone: "neutral",
    icon: "minus",
    hint: "The name is registered with other fields. The registered record stays as it is.",
  },
  {
    key: "unchanged",
    label: "Same",
    tone: "neutral",
    icon: "check",
    hint: "The registry holds this service with the same fields. Nothing to do.",
  },
];

export function actionInfo(action: ImportAction): ActionInfo {
  return ACTIONS.find((a) => a.key === action) ?? ACTIONS[0];
}

export interface PolicyChoice {
  key: OnConflict;
  title: string;
  /** What it does to a service that is registered with other fields. */
  consequence: string;
}

export const POLICIES: readonly PolicyChoice[] = [
  {
    key: "fail",
    title: "Stop and show me",
    consequence:
      "The import writes nothing while one registered service differs from the file. The safe choice for a first import.",
  },
  {
    key: "skip",
    title: "Keep the registered one",
    consequence:
      "Only services that are not registered yet are created. What is registered stays as it is.",
  },
  {
    key: "replace",
    title: "Replace with the file",
    consequence:
      "The file wins: the fields of a registered service are overwritten, and a field the file leaves out goes back to its default. Builds and connections stay.",
  },
];

/** `1.2 KB`, `340 KB`, `1.0 MB`. */
export function sizeLabel(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export interface FileCheck {
  /** One sentence when the text cannot be a services file, else "". */
  problem: string;
  /** Entries in the file, when it reads as one. */
  count: number;
}

/**
 * What the page can say before it asks the registry: the text is too large,
 * is not JSON, or is another kind of file. The registry checks again and is
 * the one that decides; this only saves a round trip and gives a plain
 * sentence for the common mistakes.
 */
export function checkFile(text: string, bytes: number): FileCheck {
  const no = (problem: string): FileCheck => ({ problem, count: 0 });
  if (!text.trim()) return no("The file is empty.");
  if (bytes > IMPORT_MAX_BYTES)
    return no(
      `The file is ${sizeLabel(bytes)}; one import takes ${sizeLabel(IMPORT_MAX_BYTES)} at most. Split it into several files.`,
    );
  let doc: unknown;
  try {
    doc = JSON.parse(text);
  } catch {
    return no("The file is not valid JSON.");
  }
  if (!doc || typeof doc !== "object" || Array.isArray(doc))
    return no(
      `The file must be a JSON object with "kind", "version" and "services".`,
    );
  const d = doc as Record<string, unknown>;
  if (d["kind"] !== IMPORT_KIND)
    return no(
      `This is not a services file: "kind" must be "${IMPORT_KIND}"${
        typeof d["kind"] === "string"
          ? `, the file says "${d["kind"].slice(0, 60)}"`
          : ""
      }.`,
    );
  if (typeof d["version"] === "number" && d["version"] > IMPORT_VERSION)
    return no(
      `The file has version ${d["version"]}; this page reads version ${IMPORT_VERSION}. It was written by a newer release.`,
    );
  if (!Array.isArray(d["services"])) return no(`"services" must be a list.`);
  if (d["services"].length > IMPORT_MAX_ENTRIES)
    return no(
      `The file holds ${d["services"].length} services; one import takes ${IMPORT_MAX_ENTRIES} at most. Split it into several files.`,
    );
  if (!d["services"].length) return no("The file holds no service.");
  return { problem: "", count: d["services"].length };
}

/** How many services an import of this plan writes. */
export function writeCount(r: ImportResult): number {
  return r.counts.create + r.counts.replace;
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** "12 services in the file: 9 new, 1 to replace, 2 the same." */
export function planSentence(r: ImportResult): string {
  const parts = [
    r.counts.create ? `${r.counts.create} new` : "",
    r.counts.replace ? `${r.counts.replace} to replace` : "",
    r.counts.skip ? `${r.counts.skip} kept as registered` : "",
    r.counts.unchanged ? `${r.counts.unchanged} the same` : "",
    r.counts.conflict ? plural(r.counts.conflict, "conflict", "conflicts") : "",
    r.counts.invalid ? `${r.counts.invalid} refused` : "",
  ].filter(Boolean);
  return `${plural(r.total, "service", "services")} in the file: ${parts.join(", ")}.`;
}

/** Why the plan cannot be imported, or "" when it can. */
export function planBlocker(r: ImportResult | null): string {
  if (!r) return "The registry has not read the file yet.";
  if (r.counts.invalid)
    return `${plural(r.counts.invalid, "entry is", "entries are")} refused. Correct the file and choose it again: an import writes all of a file or none of it.`;
  if (r.counts.conflict)
    return `${plural(r.counts.conflict, "registered service differs", "registered services differ")} from the file. Choose to keep or to replace.`;
  if (!writeCount(r))
    return "The registry already holds every service of this file. There is nothing to import.";
  return "";
}

/** What Import does, in one sentence, for a plan with no blocker. */
export function writeSentence(r: ImportResult): string {
  const parts = [
    r.counts.create
      ? `creates ${plural(r.counts.create, "service", "services")}`
      : "",
    r.counts.replace
      ? `replaces the fields of ${plural(r.counts.replace, "registered service", "registered services")}`
      : "",
  ].filter(Boolean);
  const rest = r.counts.skip + r.counts.unchanged;
  const kept = !rest
    ? ""
    : rest === 1
      ? "; 1 registered service stays as it is"
      : `; ${rest} registered services stay as they are`;
  return `Import ${parts.join(" and ")} in one write${kept}.`;
}

/** An entry is shown by its name; one without a usable name by its place. */
export function entryLabel(e: ImportEntry): string {
  return e.name || `services[${e.index}]`;
}

/** One line under an entry: what would change, or why it is refused. */
export function entryDetail(e: ImportEntry): string[] {
  if (e.problems.length)
    return e.problems.map((p) =>
      p.field ? `${p.field}: ${p.message}` : p.message,
    );
  if (e.changes.length && e.action !== "unchanged") {
    const verb =
      e.action === "replace"
        ? "Changes"
        : e.action === "skip"
          ? "Differs, kept"
          : "Differs in";
    return [`${verb}: ${e.changes.join(", ")}`];
  }
  return [];
}

/** The rows of the review list: one action or all, and a text filter. */
export function shownEntries(
  r: ImportResult,
  action: ImportAction | "",
  query: string,
): ImportEntry[] {
  const q = query.trim().toLowerCase();
  return r.entries.filter(
    (e) =>
      (!action || e.action === action) &&
      (!q ||
        entryLabel(e).toLowerCase().includes(q) ||
        entryDetail(e).some((d) => d.toLowerCase().includes(q))),
  );
}

/** The plan a blocked apply answers in `detail` (409 or 422), or null. */
export function planOfError(e: unknown): ImportResult | null {
  const detail = (e as { error?: { detail?: unknown } })?.error?.detail;
  if (!detail || typeof detail !== "object" || Array.isArray(detail))
    return null;
  const d = detail as Partial<ImportResult>;
  return Array.isArray(d.entries) && d.counts ? (d as ImportResult) : null;
}

/** One sentence for a call that did not answer with a plan. */
export function importError(e: unknown): string {
  const err = e as { status?: number; error?: { detail?: unknown } };
  if (err?.status === 0) return "The scenario service did not answer.";
  // a registry from before phase 6 knows the path only as a service's name
  if (err?.status === 405 || err?.status === 404)
    return "This registry is older than the import (ADR-0022 phase 6). Update scenario-service.";
  if (err?.status === 413)
    return "The registry refused the file as too large. Split it into several files.";
  const detail = err?.error?.detail;
  if (typeof detail === "string") return detail;
  return `The registry did not read the file (HTTP ${err?.status ?? "?"}).`;
}

/** The names an applied import wrote, by action, for the last screen. */
export function written(r: ImportResult): {
  created: string[];
  replaced: string[];
} {
  const of = (a: ImportAction) =>
    r.entries.filter((e) => e.action === a).map((e) => e.name);
  return { created: of("create"), replaced: of("replace") };
}

export interface Drift {
  entry: ImportEntry;
  /** What the review said would happen to it. */
  was: ImportAction;
}

/**
 * The entries an import handled differently than the review showed. The
 * registry plans again when it writes: a service somebody registered or
 * edited in between gets the chosen rule applied as the registry is then.
 */
export function drift(
  reviewed: ImportResult | null,
  applied: ImportResult,
): Drift[] {
  if (!reviewed) return [];
  const before = new Map(reviewed.entries.map((e) => [e.index, e.action]));
  return applied.entries
    .filter((e) => before.has(e.index) && before.get(e.index) !== e.action)
    .map((e) => ({ entry: e, was: before.get(e.index) as ImportAction }));
}

/** "hsm: reviewed as Same, imported as Replace". */
export function driftLine(d: Drift): string {
  return `${entryLabel(d.entry)}: reviewed as ${actionInfo(d.was).label}, imported as ${actionInfo(d.entry.action).label}`;
}

/** What an applied import did, in one sentence. */
export function doneSentence(r: ImportResult): string {
  const { created, replaced } = written(r);
  if (!created.length && !replaced.length)
    return "Nothing was written: the registry already held what the file says, or kept its own records.";
  const parts = [
    created.length
      ? `${plural(created.length, "service", "services")} created`
      : "",
    replaced.length ? `${replaced.length} replaced` : "",
  ].filter(Boolean);
  return `${parts.join(", ")}. The registry holds what the file says.`;
}

/** A sample the page shows: the shape, with values nobody mistakes for real. */
export const SAMPLE_FILE = `{
  "kind": "${IMPORT_KIND}",
  "version": ${IMPORT_VERSION},
  "services": [
    {
      "name": "card-switch",
      "title": "Card switch",
      "owner": "Switching team",
      "contact": "#switch-oncall",
      "tier": "critical",
      "lifecycle": "active",
      "tags": ["cards"],
      "links": [{ "label": "Runbook", "url": "https://wiki.example/switch" }],
      "depends_on": ["hsm"]
    },
    { "name": "hsm", "title": "HSM", "tier": "critical" }
  ]
}`;
