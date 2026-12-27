/**
 * payShield HSM connection wizard (ADR-0017): the pure part. Nothing here
 * talks to a server.
 */
import {
  Connection,
  DEFAULT_PAYSHIELD,
  blankConnection,
} from "./connection.models";
import {
  hostProblem,
  nameProblems,
  portProblem,
  slugName,
} from "./wizard/wizard.model";

export interface PayShieldWizardForm {
  name: string;
  description: string;
  /** Registered service this connection belongs to (ADR-0022); "" = none. */
  service: string;
  host: string;
  port: number | null;
  /** Width of the message header the HSM is configured for (characters).
   *  PayProbe numbers each command in it (0001, 0002, …) and matches the
   *  echoed header to the caller, so commands can be in flight at once. */
  headerLength: number;
  responseTimeoutSec: number;
  saveUntested: boolean;
}

export const HEADER_LENGTHS = [2, 4, 6, 8] as const;

export function blankPayShieldWizard(): PayShieldWizardForm {
  return {
    name: "",
    description: "",
    service: "",
    host: "",
    port: 1500,
    headerLength: 4,
    responseTimeoutSec: DEFAULT_PAYSHIELD.responseTimeoutSec,
    saveUntested: false,
  };
}

export function nameStepProblems(
  f: PayShieldWizardForm,
  existingNames: readonly string[],
): string[] {
  return nameProblems(f.name, existingNames);
}

export function addressProblems(f: PayShieldWizardForm): string[] {
  const out: string[] = [];
  const h = hostProblem(f.host);
  if (h) out.push(h);
  const p = portProblem(f.port);
  if (p) out.push(p);
  if (!(f.headerLength >= 1 && f.headerLength <= 16))
    out.push("The header length must be 1 to 16 characters.");
  if (!(f.responseTimeoutSec > 0))
    out.push("The response timeout must be above 0 s.");
  return out;
}

/** The first bytes of an NC command under this header length, drawn. */
export function ncFrame(
  headerLength: number,
): { kind: string; text: string }[] {
  const header = "1".padStart(Math.max(1, headerLength), "0");
  const len = header.length + 2; // header + "NC"
  return [
    {
      kind: "len",
      text: len
        .toString(16)
        .padStart(4, "0")
        .toUpperCase()
        .replace(/(..)(..)/, "$1 $2"),
    },
    { kind: "hdr", text: `"${header}"` },
    { kind: "mti", text: '"NC"' },
  ];
}

/** The ordinary connection the wizard saves; same shape the editor emits. */
export function toConnection(f: PayShieldWizardForm): Connection {
  const c = blankConnection(slugName(f.name));
  c.adapter = "payshield";
  c.mode = "outbound";
  if (f.description.trim()) c.description = f.description.trim();
  if (f.service) c.service = f.service;
  c.host = f.host.trim();
  c.port = Number(f.port ?? 0);
  c.payshield = {
    // only its width matters: the adapter numbers each command itself
    header: "0".repeat(f.headerLength),
    responseTimeoutSec: f.responseTimeoutSec,
  };
  return c;
}
