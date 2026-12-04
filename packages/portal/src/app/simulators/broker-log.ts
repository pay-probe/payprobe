import type { SimulatorLogLine } from "../run-monitor/run-api.service";

/** Pure helpers that render a broker-consumed message (Kafka ADR-0015, NATS
 *  ADR-0006) in a simulator's "Recent traffic" log. ISO 8583 lines carry
 *  `mti`, payShield lines `command`; a broker line carries `topic` or
 *  `subject` and a decoded `body`. */

/** True for a Kafka record or a NATS message. */
export function isBrokerLine(line: SimulatorLogLine): boolean {
  return line.topic != null || line.subject != null;
}

/** Where it came from: `topic[partition]@offset` (Kafka) or the subject (NATS). */
export function brokerWhere(line: SimulatorLogLine): string {
  if (line.topic != null) {
    const part = line.partition != null ? `[${line.partition}]` : "";
    const off = line.offset != null ? `@${line.offset}` : "";
    return `${line.topic}${part}${off}`;
  }
  return line.subject ?? "";
}

/** The record time as local HH:MM:SS, or "" when the record carries none. */
export function brokerTime(line: SimulatorLogLine): string {
  if (typeof line.timestamp !== "number" || line.timestamp <= 0) return "";
  return new Date(line.timestamp).toLocaleTimeString();
}

const SUMMARY_MAX = 160;

/** The body on one line, cut at 160 characters. */
export function brokerBodySummary(line: SimulatorLogLine): string {
  const text = compact(line.body);
  return text.length > SUMMARY_MAX ? `${text.slice(0, SUMMARY_MAX)}…` : text;
}

/** Key, headers and body, pretty-printed, for the expanded view. */
export function brokerDetail(line: SimulatorLogLine): string {
  const out: Record<string, unknown> = {};
  if (line.key != null && line.key !== "") out["key"] = line.key;
  if (line.headers && Object.keys(line.headers).length)
    out["headers"] = line.headers;
  if (line.schema_id != null) out["schema_id"] = line.schema_id;
  out["body"] = line.body ?? null;
  return JSON.stringify(out, null, 2);
}

function compact(value: unknown): string {
  if (value == null) return "";
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

/** Breakdown label column wide enough for the longest key (the labels are
 *  monospace, so one `ch` per character), at least `minCh` and at most 45 %
 *  of the row. MTIs fit the minimum; Kafka topics need more. */
export function breakdownKeyWidth(
  rows: { key: string }[],
  minCh: number,
): string {
  const longest = rows.reduce((n, r) => Math.max(n, r.key.length), 0);
  return `min(${Math.max(minCh, longest + 1)}ch, 45%)`;
}

/** Title of the per-message breakdown: what `by_mti` is keyed by. */
export function breakdownTitle(protocol?: string): string {
  const p = (protocol || "").toLowerCase();
  if (p === "kafka") return "Topics";
  if (p === "nats") return "Subjects";
  return "Message types";
}
