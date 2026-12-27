/**
 * ISO 8583 over TCP connection wizard (ADR-0017): the pure part. Form state,
 * the framing preset cards, paste-a-frame detection (decision 8), the checks
 * that gate each step, the failed-test-to-step mapping (decision 9) and the
 * mapping onto the ordinary {@link Connection}. Nothing here talks to a server.
 */
import {
  Connection,
  DEFAULT_FRAMING,
  FramingConfig,
  FramingPreset,
  HealthCheckMode,
  blankConnection,
  parseJsonObject,
} from "./connection.models";
import {
  hostProblem,
  nameProblems,
  portProblem,
  slugName,
} from "./wizard/wizard.model";
import type { ConnectionTestResult } from "./connections.service";

/** outbound: PayProbe dials your host. inbound: PayProbe listens and your
 *  host or terminal dials it (a participant flow answers). */
export type IsoDirection = "outbound" | "inbound";

export interface IsoWizardForm {
  direction: IsoDirection | null;
  name: string;
  description: string;
  /** Registered service this connection belongs to (ADR-0022); "" = none. */
  service: string;
  host: string;
  port: number | null;
  connectTimeoutSec: number;
  responseTimeoutSec: number;
  /** "" = the stock ISO 8583:1987 table. */
  messageFormatId: string;
  framing: FramingConfig;
  correlationField: string;
  signOn: boolean;
  keepaliveEnabled: boolean;
  keepaliveIntervalSec: number;
  healthMode: HealthCheckMode;
  healthSettleMs: number | null;
  healthAction: string;
  healthPayloadJson: string;
  /** Prove-it step, outbound only: save although the test did not pass. */
  saveUntested: boolean;
}

export function blankIsoWizard(): IsoWizardForm {
  const base = blankConnection();
  return {
    direction: null,
    name: "",
    description: "",
    service: "",
    host: "",
    port: null,
    connectTimeoutSec: base.connectTimeoutSec,
    responseTimeoutSec: base.responseTimeoutSec,
    messageFormatId: "",
    framing: presetFraming("binary2"),
    correlationField: "11",
    signOn: true,
    keepaliveEnabled: true,
    keepaliveIntervalSec: 30,
    healthMode: "probe",
    healthSettleMs: null,
    healthAction: "",
    healthPayloadJson: "",
    saveUntested: false,
  };
}

// -- framing presets -----------------------------------------------------------

export interface WizardPreset {
  name: FramingPreset;
  /** One line: what the bytes look like. */
  desc: string;
  set: Partial<FramingConfig>;
}

/** Every key a preset resets, so a preset card replaces the framing whole. */
const PRESET_BASE: Partial<FramingConfig> = {
  mode: "length_prefix",
  lengthPrefixBytes: 2,
  lengthEncoding: "binary",
  byteOrder: "big",
  lengthIncludesPrefix: false,
  lengthIncludesHeader: true,
  tpduBytes: 0,
  tpduOutboundHex: "",
  headerHex: "",
  trailerHex: "",
  linkLevel: "",
};

const lp = (
  bytes: number,
  enc: FramingConfig["lengthEncoding"],
  extra: Partial<FramingConfig> = {},
): Partial<FramingConfig> => ({
  lengthPrefixBytes: bytes,
  lengthEncoding: enc,
  ...extra,
});

/** Mirror of `payprobe_common.link_framing.FRAMING_PRESETS` as explicit keys
 *  (the third copy ADR-0017 names; the spec pins it to the server's list). */
export const WIZARD_PRESETS: WizardPreset[] = [
  {
    name: "binary2",
    desc: "2-byte big-endian length of the body. The ISO 8583 norm.",
    set: lp(2, "binary"),
  },
  {
    name: "ascii4",
    desc: "4 ASCII digits (0076). The usual POS terminal link.",
    set: lp(4, "ascii"),
  },
  {
    name: "bcd2",
    desc: "2-byte packed BCD length (00 76 for 76).",
    set: lp(2, "bcd"),
  },
  {
    name: "binary2_inclusive",
    desc: "2-byte binary length that counts itself too.",
    set: lp(2, "binary", { lengthIncludesPrefix: true }),
  },
  {
    name: "binary2_pad2",
    desc: "2-byte binary length, then two zero bytes it does not count.",
    set: lp(2, "binary", { headerHex: "0000", lengthIncludesHeader: false }),
  },
  {
    name: "binary4_pad14_inclusive",
    desc: "4-byte binary length counting itself and 14 zero bytes after it.",
    set: lp(4, "binary", {
      lengthIncludesPrefix: true,
      headerHex: "00".repeat(14),
    }),
  },
  {
    name: "ascii2",
    desc: "2 ASCII digits (max 99 bytes).",
    set: lp(2, "ascii"),
  },
  {
    name: "ascii5",
    desc: "5 ASCII digits.",
    set: lp(5, "ascii"),
  },
  {
    name: "ascii6",
    desc: "6 ASCII digits.",
    set: lp(6, "ascii"),
  },
  {
    name: "ascii4_trailer",
    desc: "4 ASCII digits, the body, then an ETX (03) not counted.",
    set: lp(4, "ascii", { trailerHex: "03" }),
  },
  {
    name: "hex4",
    desc: "4 ASCII hex digits (004C for 76).",
    set: lp(4, "hex"),
  },
  {
    name: "stx_etx_lrc",
    desc: "No length: STX, body, ETX, then an LRC byte.",
    set: {
      mode: "delimited",
      startHex: "02",
      endHex: "03",
      checksum: "lrc",
    },
  },
];

/** The first cards shown; the rest sit behind "more presets". */
export const COMMON_PRESETS: FramingPreset[] = [
  "binary2",
  "ascii4",
  "bcd2",
  "binary2_inclusive",
  "stx_etx_lrc",
];

/** A whole framing for `preset` (its label kept, so the record reads it). */
export function presetFraming(name: FramingPreset): FramingConfig {
  const p = WIZARD_PRESETS.find((x) => x.name === name);
  return {
    ...DEFAULT_FRAMING,
    ...PRESET_BASE,
    ...(p?.set ?? {}),
    preset: name,
  };
}

/** The preset a framing still equals, or null once it was fine-tuned. */
export function activePreset(f: FramingConfig): FramingPreset | null {
  for (const p of WIZARD_PRESETS) {
    const want = presetFraming(p.name);
    const keys = Object.keys(want) as (keyof FramingConfig)[];
    if (keys.every((k) => k === "preset" || (want[k] ?? "") === (f[k] ?? "")))
      return p.name;
  }
  return null;
}

/** One coloured piece of a frame drawn byte by byte. */
export interface FrameSegment {
  kind: "len" | "hdr" | "mti" | "body" | "trl";
  text: string;
}

/** The first bytes of a frame carrying a `body`-byte message under `f`
 *  (MTI 0200 shown in ASCII), for the preset cards and the review. */
export function frameSegments(f: FramingConfig, body = 76): FrameSegment[] {
  const hexPairs = (h: string) =>
    (
      h
        .replace(/[^0-9a-fA-F]/g, "")
        .toUpperCase()
        .match(/../g) ?? []
    ).join(" ");
  if (f.mode === "delimited") {
    return [
      { kind: "hdr", text: `STX ${f.startHex || "02"}` },
      { kind: "mti", text: "0200" },
      { kind: "body", text: "…" },
      {
        kind: "trl",
        text: `ETX ${f.endHex || "03"}${f.checksum === "lrc" ? " LRC" : ""}`,
      },
    ];
  }
  const n = Math.max(1, Math.min(8, Number(f.lengthPrefixBytes) || 2));
  const header = (f.headerHex || "").replace(/[^0-9a-fA-F]/g, "");
  const tpdu = (f.tpduOutboundHex || "").replace(/[^0-9a-fA-F]/g, "");
  const hdrLen = header.length / 2 + tpdu.length / 2;
  const counted =
    body +
    (f.lengthIncludesHeader ? hdrLen : 0) +
    (f.lengthIncludesPrefix ? n : 0);
  let len: string;
  if (f.lengthEncoding === "ascii")
    len = `"${String(counted).padStart(n, "0").slice(-n)}"`;
  else if (f.lengthEncoding === "hex")
    len = `"${counted.toString(16).toUpperCase().padStart(n, "0").slice(-n)}"`;
  else if (f.lengthEncoding === "bcd")
    len = hexPairs(
      String(counted)
        .padStart(2 * n, "0")
        .slice(-2 * n),
    );
  else {
    const pairs =
      counted
        .toString(16)
        .padStart(2 * n, "0")
        .slice(-2 * n)
        .match(/../g) ?? [];
    if (f.byteOrder === "little") pairs.reverse();
    len = pairs.join(" ").toUpperCase();
  }
  const out: FrameSegment[] = [{ kind: "len", text: len }];
  if (tpdu) out.push({ kind: "hdr", text: hexPairs(tpdu) });
  if (header)
    out.push({
      kind: "hdr",
      text: header.length > 8 ? `${header.length / 2} × 00` : hexPairs(header),
    });
  out.push({ kind: "mti", text: "0200" }, { kind: "body", text: "…" });
  if (f.trailerHex) out.push({ kind: "trl", text: hexPairs(f.trailerHex) });
  return out;
}

// -- paste a frame (decision 8) ------------------------------------------------

export interface FrameMatch {
  preset: FramingPreset;
  /** A 5-byte TPDU (60 …) sits between the length and the message. */
  tpdu: boolean;
  declared: number;
  bodyBytes: number;
  /** The message type the body starts with, when it reads as one. */
  mti: string | null;
  mtiEncoding: "ascii" | "bcd" | null;
}

export interface FrameDetection {
  bytes: number;
  matches: FrameMatch[];
  /** Why nothing could be read, or a hint when nothing matched. */
  note: string;
}

/** Bytes from pasted hex: spaces, newlines, `0x`, `:` and `-` are ignored. */
export function parseHex(text: string): number[] | null {
  const clean = text.replace(/0x/gi, "").replace(/[\s:,-]/g, "");
  if (!clean || clean.length % 2 || /[^0-9a-fA-F]/.test(clean)) return null;
  return (clean.match(/../g) ?? []).map((h) => parseInt(h, 16));
}

function readLength(
  b: number[],
  n: number,
  enc: FramingConfig["lengthEncoding"],
): number | null {
  if (b.length < n) return null;
  const head = b.slice(0, n);
  if (enc === "binary") return head.reduce((acc, x) => acc * 256 + x, 0);
  if (enc === "bcd") {
    const digits = head.map((x) => x.toString(16).padStart(2, "0")).join("");
    return /^\d+$/.test(digits) ? Number(digits) : null;
  }
  const text = String.fromCharCode(...head);
  if (enc === "ascii") return /^\d+$/.test(text) ? Number(text) : null;
  return /^[0-9a-fA-F]+$/.test(text) ? parseInt(text, 16) : null;
}

function readMti(b: number[]): Pick<FrameMatch, "mti" | "mtiEncoding"> {
  const ascii = String.fromCharCode(...b.slice(0, 4));
  if (/^[0-9]{4}$/.test(ascii)) return { mti: ascii, mtiEncoding: "ascii" };
  const bcd = b
    .slice(0, 2)
    .map((x) => x.toString(16).padStart(2, "0"))
    .join("");
  if (b.length >= 2 && /^[0-9]{4}$/.test(bcd) && /^0[1-9]/.test(bcd))
    return { mti: bcd, mtiEncoding: "bcd" };
  return { mti: null, mtiEncoding: null };
}

/**
 * Which framing presets read `hex` as exactly one whole frame: the declared
 * length must account for every byte after the prefix. A TPDU variant is
 * tried where the byte after the prefix is 0x60. A suggestion only: the
 * caller auto-selects when exactly one preset fits.
 */
export function detectFraming(hex: string): FrameDetection {
  const b = parseHex(hex);
  if (!b)
    return {
      bytes: 0,
      matches: [],
      note: "Paste whole bytes as hex (pairs like 00 4C 30 38 …).",
    };
  const matches: FrameMatch[] = [];
  let longest = 0;
  for (const p of WIZARD_PRESETS) {
    const f = presetFraming(p.name);
    if (f.mode === "delimited") {
      const end = b.length - 2;
      if (b[0] === 0x02 && end > 1 && b[end] === 0x03) {
        const lrc = b.slice(1, end + 1).reduce((x, y) => x ^ y, 0);
        if (lrc === b[b.length - 1])
          matches.push({
            preset: p.name,
            tpdu: false,
            declared: end - 1,
            bodyBytes: end - 1,
            ...readMti(b.slice(1)),
          });
      }
      continue;
    }
    const n = f.lengthPrefixBytes;
    const declared = readLength(b, n, f.lengthEncoding);
    if (declared === null) continue;
    longest = Math.max(longest, declared);
    const header = (f.headerHex || "").length / 2;
    const trailer = (f.trailerHex || "").length / 2;
    const tries = b[n] === 0x60 && header === 0 ? [0, 5] : [0];
    for (const tp of tries) {
      const hdr = header + tp;
      const body = b.length - n - hdr - trailer;
      if (body <= 0) continue;
      const expected =
        body +
        (f.lengthIncludesHeader ? hdr : 0) +
        (f.lengthIncludesPrefix ? n : 0);
      if (expected !== declared) continue;
      if (header && b.slice(n, n + header).some((x) => x !== 0)) continue;
      if (trailer && b[b.length - 1] !== parseInt(f.trailerHex || "0", 16))
        continue;
      matches.push({
        preset: p.name,
        tpdu: tp > 0,
        declared,
        bodyBytes: body,
        ...readMti(b.slice(n + hdr)),
      });
    }
  }
  // a frame whose message reads as an MTI is the likelier reading
  matches.sort((x, y) => Number(!!y.mti) - Number(!!x.mti));
  let note = "";
  if (!matches.length)
    note =
      longest > b.length
        ? "No preset fits: the frame looks cut short (a length prefix declares more bytes than were pasted). Paste the whole frame."
        : "No preset reads these bytes as one whole frame. Fine-tune the framing by hand, or paste exactly one frame, starting at its first byte.";
  return { bytes: b.length, matches, note };
}

/** The framing a detection match stands for (TPDU added when found). */
export function framingFromMatch(m: FrameMatch, hex: string): FramingConfig {
  const f = presetFraming(m.preset);
  if (m.tpdu) {
    const b = parseHex(hex) ?? [];
    const n = f.lengthPrefixBytes;
    f.tpduBytes = 5;
    f.tpduOutboundHex = b
      .slice(n, n + 5)
      .map((x) => x.toString(16).padStart(2, "0"))
      .join("")
      .toUpperCase();
  }
  return f;
}

// -- step gates ------------------------------------------------------------------

export function directionProblems(
  f: IsoWizardForm,
  existingNames: readonly string[],
): string[] {
  const out: string[] = [];
  if (!f.direction) out.push("Choose who opens the connection.");
  out.push(...nameProblems(f.name, existingNames));
  return out;
}

export function addressProblems(f: IsoWizardForm): string[] {
  const out: string[] = [];
  const inbound = f.direction === "inbound";
  if (!inbound || f.host.trim()) {
    const h = hostProblem(f.host);
    if (h) out.push(h);
  }
  const p = portProblem(f.port, inbound);
  if (p) out.push(p);
  if (!inbound && !(f.connectTimeoutSec > 0))
    out.push("The connect timeout must be above 0 s.");
  return out;
}

const HEX_OK = (v: string | undefined) =>
  !v || (/^[0-9a-fA-F]*$/.test(v) && v.length % 2 === 0);

export function formatProblems(f: IsoWizardForm): string[] {
  const out: string[] = [];
  const de = Number(f.correlationField);
  if (!Number.isInteger(de) || de < 2 || de > 128)
    out.push("The correlation field must be a data element number, 2 to 128.");
  const fr = f.framing;
  if (fr.mode === "delimited") {
    if (
      !fr.startHex ||
      !fr.endHex ||
      !HEX_OK(fr.startHex) ||
      !HEX_OK(fr.endHex)
    )
      out.push("Start and end bytes must each be at least one byte of hex.");
  } else {
    const n = Number(fr.lengthPrefixBytes);
    if (!(n >= 1 && n <= 8))
      out.push("The length prefix must be 1 to 8 bytes.");
    if (!HEX_OK(fr.headerHex))
      out.push("The message header must be an even number of hex digits.");
    if (!HEX_OK(fr.trailerHex))
      out.push("The trailer must be an even number of hex digits.");
    if (!HEX_OK(fr.tpduOutboundHex))
      out.push("The TPDU must be an even number of hex digits.");
  }
  return out;
}

export function sessionProblems(f: IsoWizardForm): string[] {
  const out: string[] = [];
  if (f.keepaliveEnabled && !(f.keepaliveIntervalSec >= 1))
    out.push("The keep-alive interval must be at least 1 s.");
  if (!(f.responseTimeoutSec > 0))
    out.push("The response timeout must be above 0 s.");
  if (f.direction === "outbound" && f.healthMode === "message") {
    if (!f.healthAction.trim())
      out.push(
        "A health-check message needs an action (for example send_0800).",
      );
    if (
      f.healthPayloadJson.trim() &&
      parseJsonObject(f.healthPayloadJson) === null
    )
      out.push("The health-check payload must be a JSON object.");
  }
  return out;
}

// -- a failed test, pointed at a step (decision 9) -----------------------------

export interface FailureHint {
  /** The wizard step most likely at fault (2 address, 3 format, 4 session). */
  step: 2 | 3 | 4;
  text: string;
}

export function failureHint(r: ConnectionTestResult): FailureHint | null {
  if (r.ok) return null;
  const err = `${r.error ?? ""} ${r.health?.error ?? ""}`.toLowerCase();
  const sent = (r.wire ?? []).some((e) => e.dir === "tx");
  if (/refused|errno 61|errno 111/.test(err))
    return {
      step: 2,
      text: "Nothing accepts connections at this address. Check host and port, and that the host is up and lets this server in.",
    };
  if (/not known|nodename|getaddrinfo|name resolution|no address/.test(err))
    return {
      step: 2,
      text: "The host name does not resolve from the orchestrator.",
    };
  if (!sent && /timeout|timed out/.test(err))
    return {
      step: 2,
      text: "The connection attempt got no answer: a firewall, a wrong host, or a host that is down.",
    };
  if (/not with a healthy reply/.test(err))
    return {
      step: 4,
      text: "The host answered, so the address and the framing work. Its reply was not a success: check the echo / sign-on message, or use health mode connect.",
    };
  if (sent && /closed|reset|eof|incomplete/.test(err))
    return {
      step: 3,
      text: "The host hung up after our frame. Most often the framing or the length prefix does not match what it expects.",
    };
  if (sent && /no reply|timeout|timed out/.test(err))
    return {
      step: 3,
      text: "The host took our frame and said nothing. Check the framing (a host waiting for more bytes stays silent), then the echo message on the session step.",
    };
  return null;
}

// -- the connection --------------------------------------------------------------

/** The ordinary connection the wizard saves; same shape the editor emits. */
export function toConnection(f: IsoWizardForm): Connection {
  const c = blankConnection(slugName(f.name));
  const inbound = f.direction === "inbound";
  c.adapter = "tcp";
  c.protocol = "iso8583";
  c.mode = inbound ? "inbound" : "outbound";
  if (f.description.trim()) c.description = f.description.trim();
  if (f.service) c.service = f.service;
  c.host = f.host.trim() || (inbound ? "0.0.0.0" : "");
  c.port = Number(f.port ?? 0);
  c.connectTimeoutSec = f.connectTimeoutSec;
  c.responseTimeoutSec = f.responseTimeoutSec;
  c.messageFormatId = f.messageFormatId;
  c.framing = { ...f.framing };
  c.correlation = {
    field: String(Number(f.correlationField)),
    autoGenerate: true,
  };
  c.signOn = f.signOn;
  c.keepalive = {
    enabled: f.keepaliveEnabled,
    intervalSec: f.keepaliveIntervalSec,
  };
  c.healthCheck = inbound
    ? { mode: "probe", action: "", payloadJson: "", settleMs: null }
    : {
        mode: f.healthMode,
        action: f.healthMode === "message" ? f.healthAction.trim() : "",
        payloadJson: f.healthMode === "message" ? f.healthPayloadJson : "",
        settleMs: f.healthMode === "connect" ? f.healthSettleMs : null,
      };
  return c;
}
