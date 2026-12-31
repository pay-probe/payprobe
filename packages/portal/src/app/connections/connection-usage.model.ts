/** Who uses a connection, as `GET /connections/{name}/usage` answers it
 *  (ADR-0022): the scenarios whose own steps reach the connection by the
 *  rule a run applies. The Connections page reads it before it asks to
 *  delete or rename a connection (ADR-0022 item 24): the registry's delete
 *  route asks nothing, so the person is told here. */

export type ConnectionUseHow = "pick" | "group" | "default";

export interface ConnectionUse {
  id: string;
  name: string;
  /** How its steps reach the connection: a step picks it, a step picks a
   *  group it is a member of, or it is the default of a step's type. */
  how: ConnectionUseHow[];
}

export interface ConnectionUsage {
  connection: string;
  scenarios: ConnectionUse[];
  total: number;
}

/** What the confirm dialog shows before a delete or a rename. */
export interface UsageNotice {
  message: string;
  /** One line per scenario, at most {@link MAX_NAMED_USES} and a count. */
  details: string[];
  confirmLabel: string;
}

/** Scenarios named in a notice; the count says how many there are. The
 *  assistant and the MCP tool name the same number. */
export const MAX_NAMED_USES = 5;

const HOW_LABEL: Record<ConnectionUseHow, string> = {
  pick: "a step picks it",
  group: "through a group it is a member of",
  default: "as the default of its type",
};

/** The registry's answer as the usage of `name`, or null when it is not
 *  that: another shape, or the usage of another connection. A null is shown
 *  as "could not check", never as "unused". */
export function readUsage(name: string, body: unknown): ConnectionUsage | null {
  if (!body || typeof body !== "object") return null;
  const doc = body as Record<string, unknown>;
  if (doc["connection"] !== name || !Array.isArray(doc["scenarios"])) {
    return null;
  }
  const scenarios: ConnectionUse[] = [];
  for (const entry of doc["scenarios"] as unknown[]) {
    if (!entry || typeof entry !== "object") return null;
    const use = entry as Record<string, unknown>;
    const how = Array.isArray(use["how"]) ? use["how"] : [];
    scenarios.push({
      id: String(use["id"] ?? ""),
      name: String(use["name"] ?? ""),
      how: how.filter(
        (h): h is ConnectionUseHow =>
          h === "pick" || h === "group" || h === "default",
      ),
    });
  }
  return { connection: name, scenarios, total: scenarios.length };
}

function scenarios(n: number): string {
  return n === 1 ? "1 scenario" : `${n} scenarios`;
}

/** One line per scenario: its name (its id when it has none) and how its
 *  steps reach the connection. */
export function useLines(uses: ConnectionUse[]): string[] {
  const lines = uses.slice(0, MAX_NAMED_USES).map((u) => {
    const how = u.how.map((h) => HOW_LABEL[h]).join(", ");
    return how ? `${u.name || u.id}: ${how}` : u.name || u.id;
  });
  if (uses.length > MAX_NAMED_USES) {
    lines.push(`and ${uses.length - MAX_NAMED_USES} more`);
  }
  return lines;
}

/** What to show before `name` is deleted. `usage` is null when the registry
 *  could not say: the person still decides, and is told it was not checked. */
export function deleteNotice(
  name: string,
  usage: ConnectionUsage | null,
): UsageNotice {
  if (!usage) {
    return {
      message:
        `Could not check which scenarios use “${name}”: the registry did ` +
        "not answer. A scenario that reaches it stops reaching it after " +
        "the delete.",
      details: [],
      confirmLabel: "Delete without the check",
    };
  }
  if (!usage.scenarios.length) {
    return {
      message: `Delete connection “${name}”? No scenario uses it.`,
      details: [],
      confirmLabel: "Delete",
    };
  }
  const n = usage.scenarios.length;
  return {
    message:
      `“${name}” is used by ${scenarios(n)}. After the delete ` +
      `${n === 1 ? "its" : "their"} steps no longer reach it, and a step ` +
      "that picks it fails until it is repointed.",
    details: useLines(usage.scenarios),
    confirmLabel: "Delete anyway",
  };
}

/** The uses a rename leaves behind. A step that picks the connection and a
 *  group that lists it name the old name and are not repointed. A scenario
 *  that reaches it only as the default of its type is not in the list: the
 *  renamed record carries the default flag. */
export function leftByRename(usage: ConnectionUsage): ConnectionUse[] {
  return usage.scenarios
    .map((u) => ({ ...u, how: u.how.filter((h) => h !== "default") }))
    .filter((u) => u.how.length > 0);
}

/** What to show before a connection is saved under a new name, or null when
 *  nothing names the old one and the rename needs no question. */
export function renameNotice(
  oldName: string,
  newName: string,
  usage: ConnectionUsage | null,
): UsageNotice | null {
  if (!usage) {
    return {
      message:
        `Could not check which scenarios use “${oldName}”: the registry ` +
        "did not answer. A rename does not repoint the steps and groups " +
        "that name it.",
      details: [],
      confirmLabel: "Rename without the check",
    };
  }
  const left = leftByRename(usage);
  if (!left.length) return null;
  return {
    message:
      `${scenarios(left.length)} ${left.length === 1 ? "names" : "name"} ` +
      `“${oldName}”. A rename to “${newName}” does not repoint ` +
      `${left.length === 1 ? "it" : "them"}: the steps and groups keep the ` +
      "old name, and those steps fail until they are repointed.",
    details: useLines(left),
    confirmLabel: "Rename anyway",
  };
}
