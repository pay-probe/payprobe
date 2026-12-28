/**
 * Connection wizards (ADR-0017): the pure parts every type shares. Nothing
 * here talks to a server.
 */
import { splitList } from "../connection.models";

/** The name the registry stores (mirror of scenario-service `slug()`). */
export function slugName(text: string): string {
  const s = text
    .toLowerCase()
    .replace(/[^a-z0-9_]+/g, "_")
    .replace(/^_+|_+$/g, "");
  return s || "connection";
}

/** The service a link asked the new connection to belong to
 *  (`?service=<name>`, set by the Services page and its wizard), or "". Only
 *  a text the service registry could hold as a name is taken. */
export function serviceFromUrl(url: string): string {
  const query = url.split("#")[0].split("?")[1] ?? "";
  const name = new URLSearchParams(query).get("service") ?? "";
  return /^[a-z0-9][a-z0-9-]{1,62}$/.test(name) ? name : "";
}

/** Why a wizard's name cannot be used; empty = it can. */
export function nameProblems(
  name: string,
  existingNames: readonly string[],
): string[] {
  if (!name.trim()) return ["Give the connection a name."];
  if (existingNames.includes(slugName(name)))
    return [`A connection named "${slugName(name)}" already exists.`];
  return [];
}

/** A TCP port the user typed: 1 to 65535 (0 only where `allowZero`). */
export function portProblem(
  port: number | null | undefined,
  allowZero = false,
): string | null {
  const n = Number(port);
  if (!Number.isInteger(n) || n < (allowZero ? 0 : 1) || n > 65535)
    return allowZero
      ? "The port must be 0 (pick a free one at start) or 1 to 65535."
      : "The port must be 1 to 65535.";
  return null;
}

/** A host the user typed: no scheme, no port, no spaces. */
export function hostProblem(host: string): string | null {
  const h = host.trim();
  if (!h) return "Enter the host (a name or an IP address).";
  if (/\s/.test(h) || h.includes("://"))
    return "Enter only the host name or IP, without a scheme or spaces.";
  if (/^[^\[]*:\d+$/.test(h))
    return "Put the port in the port field, not after the host.";
  return null;
}

/** `host:port` or `nats://host:port` entries that do not parse. */
export function badServerUrls(text: string): string[] {
  return splitList(text).filter(
    (s) => !/^((nats|tls|ws|wss):\/\/)?[^\s:/]+:\d{1,5}$/.test(s),
  );
}

/** One row of `POST /connections/claim-check` (ADR-0017 decision 6). */
export interface ClaimRow {
  check: string;
  ok: boolean;
  level: "ok" | "warn" | "error";
  detail: string;
}

export interface ClaimCheckResult {
  ok: boolean;
  checks: ClaimRow[];
  error?: string;
}
