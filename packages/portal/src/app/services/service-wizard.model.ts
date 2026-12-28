/**
 * The New service wizard (ADR-0022 Decision 50): the pure parts. Nothing
 * here talks to a server.
 *
 * The wizard collects three things and writes them in one fixed order on its
 * last step: the service record, the membership of each picked connection
 * (a connection save with the service's name, which needs the service to
 * exist) and the build declared for each environment.
 */
import {
  ServiceDraft,
  buildProblems,
  draftProblems,
  parseTags,
  typeLabel,
} from "./service.models";

export const WIZARD_STEPS = [
  "Identity",
  "Interfaces",
  "Dependencies and builds",
  "Review and create",
] as const;

/** A registered connection, as much of it as the wizard shows. */
export interface ConnectionChoice {
  name: string;
  adapter: string;
  protocol?: string;
  mode: "outbound" | "inbound";
  description?: string;
  disabled?: boolean;
  /** The service it belongs to now, or "". */
  service?: string;
}

/** One build the user typed on step 3. */
export interface WizardBuild {
  environment: string;
  version: string;
  source: string;
}

export function blankBuild(): WizardBuild {
  return { environment: "", version: "", source: "" };
}

/** A row with nothing typed: it is dropped, not refused. */
export function isBlankBuild(b: WizardBuild): boolean {
  return !b.environment && !b.version.trim() && !b.source.trim();
}

export function typeKeyOf(c: ConnectionChoice): string {
  return c.adapter === "tcp" ? `tcp/${c.protocol || "iso8583"}` : c.adapter;
}

/** "interface": PayProbe calls the service. "stand_in": PayProbe listens in
 *  its place (ADR-0022 Decision 7). */
export function roleOf(c: ConnectionChoice): "interface" | "stand_in" {
  return c.mode === "inbound" ? "stand_in" : "interface";
}

/** The connections step 2 lists: those with no service, or all of them,
 *  narrowed by the words typed. A picked connection always stays listed. */
export function choiceRows(
  all: readonly ConnectionChoice[],
  picked: readonly string[],
  query: string,
  onlyUnassigned: boolean,
): ConnectionChoice[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  return all
    .filter((c) => {
      if (picked.includes(c.name)) return true;
      if (onlyUnassigned && c.service) return false;
      if (!words.length) return true;
      const hay = [c.name, c.description, c.service, typeLabel(typeKeyOf(c))]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return words.every((w) => hay.includes(w));
    })
    .sort((a, b) => a.name.localeCompare(b.name));
}

/** "3 picked: 2 interfaces, 1 stand-in. 1 moves from another service." */
export function pickedSentence(
  all: readonly ConnectionChoice[],
  picked: readonly string[],
): string {
  const chosen = all.filter((c) => picked.includes(c.name));
  if (!chosen.length)
    return "None picked. The service is created without a connection; you can assign them later.";
  const interfaces = chosen.filter((c) => roleOf(c) === "interface").length;
  const standIns = chosen.length - interfaces;
  const parts = [];
  if (interfaces)
    parts.push(
      `${interfaces} ${interfaces === 1 ? "interface" : "interfaces"}`,
    );
  if (standIns)
    parts.push(`${standIns} ${standIns === 1 ? "stand-in" : "stand-ins"}`);
  const moves = chosen.filter((c) => c.service).length;
  return (
    `${chosen.length} picked: ${parts.join(", ")}.` +
    (moves
      ? ` ${moves} ${moves === 1 ? "moves" : "move"} from another service.`
      : "")
  );
}

/** Why step 1 cannot be left, one sentence each. */
export function identityProblems(
  d: ServiceDraft,
  existingNames: readonly string[],
): string[] {
  return draftProblems({ ...d, dependsOn: [] }, true, existingNames);
}

/** Why step 3 cannot be left: a build row that is half filled, names an
 *  environment twice or breaks a bound. Blank rows are ignored. */
export function buildsProblems(
  builds: readonly WizardBuild[],
  registered: readonly string[] | null,
): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  builds.forEach((b, i) => {
    if (isBlankBuild(b)) return;
    const row = `Build ${i + 1}`;
    if (!b.environment) out.push(`${row}: pick the environment.`);
    else if (seen.has(b.environment))
      out.push(`${row}: ${b.environment} already has a build above.`);
    else if (registered && !registered.includes(b.environment))
      out.push(`${row}: ${b.environment} is not a registered environment.`);
    seen.add(b.environment);
    for (const p of buildProblems(b.version, b.source))
      out.push(`${row}: ${p}`);
  });
  return out;
}

/** One write of the last step. `id` is stable across a retry. */
export interface WizardWrite {
  id: string;
  kind: "service" | "member" | "build";
  /** What the row says, as a sentence. */
  label: string;
  /** The connection or the environment the write is about. */
  target: string;
}

/** Everything Create writes, in the order it writes it. */
export function writePlan(
  d: ServiceDraft,
  connections: readonly ConnectionChoice[],
  picked: readonly string[],
  builds: readonly WizardBuild[],
): WizardWrite[] {
  const name = d.name;
  const plan: WizardWrite[] = [
    {
      id: "service",
      kind: "service",
      label: `Register the service "${d.title.trim() || name}" as ${name}`,
      target: name,
    },
  ];
  for (const c of connections.filter((x) => picked.includes(x.name))) {
    const role = roleOf(c) === "interface" ? "interface" : "stand-in";
    plan.push({
      id: `member:${c.name}`,
      kind: "member",
      label: c.service
        ? `Move connection ${c.name} from ${c.service} (${role})`
        : `Put connection ${c.name} into the service (${role})`,
      target: c.name,
    });
  }
  for (const b of builds.filter((x) => !isBlankBuild(x))) {
    plan.push({
      id: `build:${b.environment}`,
      kind: "build",
      label: `Declare build ${b.version.trim()} for ${b.environment}`,
      target: b.environment,
    });
  }
  return plan;
}

export type WriteState = "waiting" | "running" | "done" | "failed" | "skipped";

export interface WriteResult {
  state: WriteState;
  /** Why it failed, in the registry's words. */
  error?: string;
}

/** What the last step shows once the writes ran. */
export function outcome(
  plan: readonly WizardWrite[],
  results: Readonly<Record<string, WriteResult>>,
): { created: boolean; failed: WizardWrite[]; done: number } {
  const state = (w: WizardWrite) => results[w.id]?.state;
  return {
    created: results["service"]?.state === "done",
    failed: plan.filter((w) => state(w) === "failed"),
    done: plan.filter((w) => state(w) === "done").length,
  };
}

/** The writes a retry runs: everything that is not done yet. */
export function pendingWrites(
  plan: readonly WizardWrite[],
  results: Readonly<Record<string, WriteResult>>,
): WizardWrite[] {
  return plan.filter((w) => results[w.id]?.state !== "done");
}

/** A next step offered on the last screen. */
export interface NextAction {
  icon: string;
  title: string;
  hint: string;
  link: unknown[];
  query?: Record<string, string>;
}

/** What to do after the service exists, the most useful first. Only what
 *  the registry can do now is offered: a contract and a request need an
 *  assigned connection. */
export function nextActions(
  name: string,
  connections: readonly ConnectionChoice[],
  assigned: readonly string[],
): NextAction[] {
  const mine = connections.filter(
    (c) => assigned.includes(c.name) && roleOf(c) === "interface",
  );
  const http = mine.find((c) => c.adapter === "http");
  const out: NextAction[] = [
    {
      icon: "layers",
      title: "Open the service",
      hint: "Its connections, requests, scenarios, builds and last results on one page.",
      link: ["/services", name],
    },
  ];
  if (http)
    out.push({
      icon: "book",
      title: "Upload its contract",
      hint: `An OpenAPI file for ${http.name}: its operations become requests you can send.`,
      link: ["/services", name],
      query: { contract: http.name },
    });
  if (mine.length)
    out.push({
      icon: "send",
      title: "Write a request",
      hint: `One call to ${mine[0].name}, with checks on the answer. A request is a scenario of one step.`,
      link: ["/services", name],
      query: { request: "new", connection: mine[0].name },
    });
  out.push({
    icon: "plug",
    title: mine.length
      ? "Add another connection"
      : "Create its first connection",
    hint: "The connection wizards have a Service field; this service is picked for you.",
    link: ["/connections"],
    query: { service: name, new: "1" },
  });
  return out;
}

/** The facts of step 1 as the review lists them. */
export function identityFacts(d: ServiceDraft): { k: string; v: string }[] {
  const tags = parseTags(d.tags);
  const links = d.links.filter((l) => l.label.trim() || l.url.trim());
  return [
    { k: "Name", v: d.name },
    { k: "Title", v: d.title.trim() || "not set" },
    { k: "Owner", v: d.owner.trim() || "not set" },
    { k: "Contact", v: d.contact.trim() || "not set" },
    { k: "Tier", v: d.tier },
    { k: "Lifecycle", v: d.lifecycle },
    { k: "Tags", v: tags.length ? tags.join(", ") : "none" },
    {
      k: "Links",
      v: links.length ? links.map((l) => l.label).join(", ") : "none",
    },
  ];
}

/** Everything the review lists above the writes: the identity and what the
 *  service depends on. The connections and the builds are in the writes. */
export function reviewFacts(d: ServiceDraft): { k: string; v: string }[] {
  return [
    ...identityFacts(d),
    {
      k: "Depends on",
      v: d.dependsOn.length ? d.dependsOn.join(", ") : "no registered service",
    },
  ];
}
