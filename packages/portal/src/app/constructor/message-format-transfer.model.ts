import { MessageFormatDraft } from "./scenario.models";

/** The file `GET /formats/export` and `GET /formats/{id}/export` return and
 *  `POST /formats/import` reads. An entry keeps the format's id, because
 *  connections, simulators and steps refer to a format by id. */
export interface FormatExportFile {
  kind: string;
  version: number;
  formats: (MessageFormatDraft & { id: string })[];
  /** Ids of formats whose clear key material was left out of the file. */
  keys_omitted: string[];
}

/** What an existing id does to an import: refuse the file, overwrite the
 *  stored format, or keep the stored format. */
export type ImportConflictMode = "fail" | "replace" | "skip";

export interface FormatImportResult {
  created: string[];
  replaced: string[];
  skipped: string[];
  /** Ids of imported formats that came without their key material. */
  keys_missing: string[];
}

export interface FormatImportConflict {
  id: string;
  name: string;
  builtin: boolean;
}

/** The `detail` of the 409 an import with `on_conflict=fail` returns. */
export interface FormatImportConflictDetail {
  message: string;
  conflicts: FormatImportConflict[];
  total: number;
}

export interface TransferNotice {
  kind: "ok" | "warn";
  text: string;
}

/** Download name of one exported format, as the server names it:
 *  `<name>-<version>.json`, or the id when the name has no ASCII letter or
 *  digit to build a file name from. */
export function exportFilename(
  name: string,
  version: string,
  id: string,
): string {
  const clean = (text: string) =>
    text.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^[._-]+|[._-]+$/g, "");
  let stem = clean(version ? `${name}-${version}` : name);
  if (!/[A-Za-z0-9]/.test(stem)) stem = clean(id) || "message-format";
  return `${stem}.json`;
}

export function isConflictDetail(
  detail: unknown,
): detail is FormatImportConflictDetail {
  const d = detail as FormatImportConflictDetail | null;
  return (
    !!d &&
    typeof d === "object" &&
    Array.isArray(d.conflicts) &&
    typeof d.total === "number"
  );
}

/** How many formats of a refused file do not exist yet. */
export function newCount(detail: FormatImportConflictDetail): number {
  return detail.total - detail.conflicts.length;
}

function quoted(names: string[]): string {
  return names.map((n) => `“${n}”`).join(", ");
}

function plural(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
}

/** The question the Replace dialog asks, or null when nothing in the file
 *  can be replaced (every conflict is a built-in id). */
export function replaceQuestion(
  detail: FormatImportConflictDetail,
): string | null {
  const custom = detail.conflicts.filter((c) => !c.builtin);
  if (!custom.length) return null;
  const builtin = detail.conflicts.length - custom.length;
  const fresh = newCount(detail);
  let text = `${plural(custom.length, "format")} in the file already exist${custom.length === 1 ? "s" : ""} here: ${quoted(custom.map((c) => c.name))}. Replace ${custom.length === 1 ? "it" : "them"} with the file's version? The stored definition is overwritten.`;
  if (fresh) text += ` ${plural(fresh, "new format")} will be created as well.`;
  if (builtin)
    text += ` ${builtin} ${builtin === 1 ? "entry" : "entries"} with a built-in id will be skipped.`;
  return text;
}

/** The question asked when the user keeps the stored formats but the file
 *  also holds formats that do not exist yet. */
export function skipQuestion(detail: FormatImportConflictDetail): string {
  const fresh = newCount(detail);
  return `Import only the ${plural(fresh, "format")} that ${fresh === 1 ? "does" : "do"} not exist yet and keep the ${plural(detail.conflicts.length, "existing one")} unchanged?`;
}

/** One line for the page after an import: what was written, what was left,
 *  and which formats still need their MAC key. */
export function importNotice(
  file: string,
  result: FormatImportResult,
  nameOf: (id: string) => string,
): TransferNotice {
  const parts: string[] = [];
  if (result.created.length) parts.push(`${result.created.length} created`);
  if (result.replaced.length) parts.push(`${result.replaced.length} replaced`);
  if (result.skipped.length)
    parts.push(`${result.skipped.length} skipped (already exist)`);
  let text = `Import of ${file}: ${parts.join(", ") || "nothing to import"}.`;
  if (result.keys_missing.length) {
    const many = result.keys_missing.length > 1;
    text += ` ${quoted(result.keys_missing.map(nameOf))} came without ${many ? "their" : "its"} key material: an export file never carries a clear key. A simulator or connection bound to a format whose MAC block has no key refuses to start. Set definition.mac.key to a \${key.NAME} reference through the formats API.`;
  }
  return { kind: result.keys_missing.length ? "warn" : "ok", text };
}

/** One line for the page after an export. */
export function exportNotice(
  filename: string,
  file: FormatExportFile,
): TransferNotice {
  let text = `Exported ${plural(file.formats.length, "format")} to ${filename}.`;
  if (!file.keys_omitted.length) return { kind: "ok", text };
  const names = file.keys_omitted.map(
    (id) => file.formats.find((f) => f.id === id)?.name ?? id,
  );
  text += ` Key material held as clear text in ${quoted(names)} (a mac.key written as hex) was left out of the file. Set it again after an import, or store it as a \${key.NAME} reference so the file keeps it.`;
  return { kind: "warn", text };
}
