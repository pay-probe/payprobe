/**
 * NATS connection wizard (ADR-0017): the pure part. Nothing here talks to a
 * server. JetStream is left to the full editor: a connect with a `jetstream`
 * block creates the stream, and no wizard check may create anything.
 */
import {
  Connection,
  DEFAULT_NATS,
  NatsConfig,
  blankConnection,
  splitList,
} from "./connection.models";
import { badServerUrls, nameProblems, slugName } from "./wizard/wizard.model";

/** outbound: scenario steps publish / request. inbound: a responder or a
 *  participant flow subscribes and answers. */
export type NatsDirection = "outbound" | "inbound";
export type NatsAuthKind = "none" | "token" | "nkey" | "creds";

export interface NatsWizardForm {
  direction: NatsDirection | null;
  name: string;
  description: string;
  /** Registered service this connection belongs to (ADR-0022); "" = none. */
  service: string;
  /** `host:port` or `nats://host:port`, comma or newline separated. */
  servers: string;
  authKind: NatsAuthKind;
  /** The token, the NKey seed, or the .creds path, per `authKind`. */
  authValue: string;
  /** outbound: default subject for publish / request ("" = each step names it). */
  subject: string;
  /** inbound: subjects subscribed to. */
  subjects: string;
  queueGroup: string;
  codec: NatsConfig["codec"];
  requestTimeoutSec: number;
}

export function blankNatsWizard(): NatsWizardForm {
  return {
    direction: null,
    name: "",
    description: "",
    service: "",
    servers: "",
    authKind: "none",
    authValue: "",
    subject: "",
    subjects: "",
    queueGroup: "",
    codec: "json",
    requestTimeoutSec: DEFAULT_NATS.requestTimeoutSec,
  };
}

/** A subject to publish on: dot-separated tokens, no spaces, no wildcards. */
export function badPublishSubject(s: string): boolean {
  return !/^[^\s.*>]+(\.[^\s.*>]+)*$/.test(s);
}

/** A subject to subscribe to: `*` matches one token, `>` the rest (last only). */
export function badSubscribeSubject(s: string): boolean {
  const tokens = s.split(".");
  return tokens.some(
    (t, i) =>
      !t ||
      /\s/.test(t) ||
      (t.includes("*") && t !== "*") ||
      (t.includes(">") && (t !== ">" || i !== tokens.length - 1)),
  );
}

export function directionProblems(
  f: NatsWizardForm,
  existingNames: readonly string[],
): string[] {
  const out: string[] = [];
  if (!f.direction) out.push("Choose what PayProbe does on this broker.");
  out.push(...nameProblems(f.name, existingNames));
  return out;
}

export function serverProblems(f: NatsWizardForm): string[] {
  const out: string[] = [];
  if (!splitList(f.servers).length) out.push("Enter at least one server.");
  const bad = badServerUrls(f.servers);
  if (bad.length)
    out.push(`Not host:port or nats://host:port: ${bad.join(", ")}`);
  if (f.authKind !== "none" && !f.authValue.trim())
    out.push(
      f.authKind === "creds"
        ? "Enter the .creds file path."
        : `Enter the ${f.authKind === "token" ? "token" : "NKey seed"}.`,
    );
  return out;
}

export function subjectProblems(f: NatsWizardForm): string[] {
  const out: string[] = [];
  if (f.direction === "inbound") {
    const subs = splitList(f.subjects);
    if (!subs.length) out.push("Enter the subject(s) PayProbe answers on.");
    const bad = subs.filter(badSubscribeSubject);
    if (bad.length)
      out.push(
        `Not a valid subject: ${bad.join(", ")} (dot-separated tokens; * for one token, > for the rest)`,
      );
    if (f.queueGroup.trim() && /\s/.test(f.queueGroup))
      out.push("A queue group name has no spaces.");
  } else if (f.subject.trim() && badPublishSubject(f.subject.trim())) {
    out.push(
      "A subject to publish on is dot-separated tokens without spaces or wildcards.",
    );
  }
  if (!(f.requestTimeoutSec > 0))
    out.push("The request timeout must be above 0 s.");
  return out;
}

/** Server entries with the scheme the client expects. */
export function serverUrls(text: string): string[] {
  return splitList(text).map((s) => (s.includes("://") ? s : `nats://${s}`));
}

/** The ordinary connection the wizard saves; same shape the editor emits.
 *  `withSubjects: false` is the broker-only probe of the servers step. */
export function toConnection(
  f: NatsWizardForm,
  withSubjects = true,
): Connection {
  const c = blankConnection(slugName(f.name));
  const inbound = f.direction === "inbound";
  c.adapter = "nats";
  c.mode = inbound ? "inbound" : "outbound";
  c.port = 4222; // unused: the servers list wins
  if (f.description.trim()) c.description = f.description.trim();
  if (f.service) c.service = f.service;
  const v = f.authValue.trim();
  c.nats = {
    ...DEFAULT_NATS,
    servers: serverUrls(f.servers).join("\n"),
    subject: withSubjects && !inbound ? f.subject.trim() : "",
    subjects: withSubjects && inbound ? splitList(f.subjects).join(", ") : "",
    queueGroup: withSubjects && inbound ? f.queueGroup.trim() : "",
    codec: f.codec,
    requestTimeoutSec: f.requestTimeoutSec,
    authToken: f.authKind === "token" ? v : "",
    authNkeySeed: f.authKind === "nkey" ? v : "",
    authCreds: f.authKind === "creds" ? v : "",
  };
  return c;
}
