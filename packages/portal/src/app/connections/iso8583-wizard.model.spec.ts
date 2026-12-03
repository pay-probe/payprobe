import { FRAMING_PRESET_NAMES, toAdapterConfig } from "./connection.models";
import {
  IsoWizardForm,
  WIZARD_PRESETS,
  activePreset,
  addressProblems,
  blankIsoWizard,
  detectFraming,
  directionProblems,
  failureHint,
  formatProblems,
  frameSegments,
  framingFromMatch,
  presetFraming,
  sessionProblems,
  toConnection,
} from "./iso8583-wizard.model";

/** The ISO 8583 wizard (ADR-0017) must save what the full editor would, gate
 *  each step on what a working link needs, read a pasted frame correctly and
 *  point a failed test at the step most likely at fault. */
describe("iso8583 wizard model", () => {
  const form = (over: Partial<IsoWizardForm>): IsoWizardForm => ({
    ...blankIsoWizard(),
    ...over,
  });
  /** An ASCII 0810 body of `n` bytes ("0810" then zeros). */
  const body = (n: number) =>
    [..."0810"].map((c) => c.charCodeAt(0)).concat(Array(n - 4).fill(0x30));
  const hex = (bytes: number[]) =>
    bytes.map((b) => b.toString(16).padStart(2, "0")).join(" ");

  it("mirrors every server framing preset, once", () => {
    expect(WIZARD_PRESETS.map((p) => p.name).sort()).toEqual(
      [...FRAMING_PRESET_NAMES].sort(),
    );
  });

  it("a preset card replaces the framing whole and is recognised again", () => {
    for (const p of WIZARD_PRESETS) {
      expect(activePreset(presetFraming(p.name))).toBe(p.name);
    }
    const tuned = { ...presetFraming("binary2"), lengthIncludesPrefix: true };
    expect(activePreset(tuned)).toBe("binary2_inclusive");
    expect(activePreset({ ...tuned, byteOrder: "little" })).toBeNull();
  });

  it("draws a preset's length prefix for a 76-byte message", () => {
    const seg = (n: Parameters<typeof presetFraming>[0]) =>
      frameSegments(presetFraming(n))[0].text;
    expect(seg("binary2")).toBe("00 4C");
    expect(seg("binary2_inclusive")).toBe("00 4E");
    expect(seg("bcd2")).toBe("00 76");
    expect(seg("ascii4")).toBe('"0076"');
    expect(seg("hex4")).toBe('"004C"');
    expect(frameSegments(presetFraming("stx_etx_lrc"))[0].text).toBe("STX 02");
  });

  it("detects binary2 from a pasted frame and selects only one reading", () => {
    const frame = [0x00, 76, ...body(76)];
    const d = detectFraming(hex(frame));
    expect(d.bytes).toBe(78);
    expect(d.matches.map((m) => m.preset)).toEqual(["binary2"]);
    expect(d.matches[0].mti).toBe("0810");
    expect(d.matches[0].mtiEncoding).toBe("ascii");
  });

  it("detects ascii4, bcd2 and an STX/ETX/LRC envelope", () => {
    const a4 = [..."0076"].map((c) => c.charCodeAt(0)).concat(body(76));
    expect(detectFraming(hex(a4)).matches.map((m) => m.preset)).toEqual([
      "ascii4",
    ]);
    const b2 = [0x00, 0x76, ...body(76)];
    expect(detectFraming(hex(b2)).matches.map((m) => m.preset)).toEqual([
      "bcd2",
    ]);
    const msg = body(20);
    const lrc = [...msg, 0x03].reduce((x, y) => x ^ y, 0);
    const stx = [0x02, ...msg, 0x03, lrc];
    expect(detectFraming(hex(stx)).matches.map((m) => m.preset)).toEqual([
      "stx_etx_lrc",
    ]);
  });

  it("finds a TPDU after a binary length and carries it into the framing", () => {
    const tpdu = [0x60, 0x00, 0x01, 0x00, 0x00];
    const frame = [0x00, 81, ...tpdu, ...body(76)];
    const d = detectFraming(hex(frame));
    const m = d.matches.find((x) => x.tpdu)!;
    expect(m.preset).toBe("binary2");
    expect(m.bodyBytes).toBe(76);
    const f = framingFromMatch(m, hex(frame));
    expect(f.tpduBytes).toBe(5);
    expect(f.tpduOutboundHex).toBe("6000010000");
  });

  it("says why nothing matched: bad hex, or a frame cut short", () => {
    expect(detectFraming("zz").note).toContain("Paste whole bytes");
    const cut = [0x00, 200, ...body(40)];
    expect(detectFraming(hex(cut)).note).toContain("cut short");
  });

  it("gates step 1 on a direction and a free name", () => {
    expect(directionProblems(blankIsoWizard(), []).length).toBe(2);
    const f = form({ direction: "outbound", name: "Acq Host" });
    expect(directionProblems(f, [])).toEqual([]);
    expect(directionProblems(f, ["acq_host"])).toEqual([
      'A connection named "acq_host" already exists.',
    ]);
  });

  it("gates step 2: outbound needs a host and port, inbound allows port 0", () => {
    const out = form({ direction: "outbound", host: "", port: null });
    expect(addressProblems(out).length).toBe(2);
    expect(
      addressProblems(
        form({ direction: "outbound", host: "h:7001", port: 7001 }),
      ),
    ).toEqual(["Put the port in the port field, not after the host."]);
    const inb = form({ direction: "inbound", host: "0.0.0.0", port: 0 });
    expect(addressProblems(inb)).toEqual([]);
  });

  it("gates step 3 on the correlation DE and valid framing hex", () => {
    expect(formatProblems(blankIsoWizard())).toEqual([]);
    expect(formatProblems(form({ correlationField: "1" })).length).toBe(1);
    const bad = { ...presetFraming("binary2"), headerHex: "0" };
    expect(formatProblems(form({ framing: bad }))).toEqual([
      "The message header must be an even number of hex digits.",
    ]);
  });

  it("gates step 4: a message health check needs an action and JSON", () => {
    const f = form({ direction: "outbound", healthMode: "message" });
    expect(sessionProblems(f).length).toBe(1);
    f.healthAction = "send_0800";
    f.healthPayloadJson = "[1]";
    expect(sessionProblems(f)).toEqual([
      "The health-check payload must be a JSON object.",
    ]);
  });

  it("points a failed test at the step most likely at fault", () => {
    const fail = (error: string, sent = false) =>
      failureHint({
        ok: false,
        latency_ms: 0,
        error,
        wire: sent
          ? [{ t_ms: 0, dir: "tx", bytes: 10, hex: "00", note: "" }]
          : [],
      });
    expect(fail("ConnectionRefusedError: [Errno 61] refused")?.step).toBe(2);
    expect(fail("gaierror: nodename nor servname provided")?.step).toBe(2);
    expect(fail("TimeoutError: ")?.step).toBe(2);
    expect(
      fail(
        "connected, but health check failed: peer closed the connection",
        true,
      )?.step,
    ).toBe(3);
    expect(
      fail("connected, but health check failed: no reply within 5s", true)
        ?.step,
    ).toBe(3);
    expect(
      fail(
        "connected, but health check failed: the host answered, but not with a healthy reply",
        true,
      )?.step,
    ).toBe(4);
    expect(failureHint({ ok: true, latency_ms: 3, error: null })).toBeNull();
  });

  it("saves what the editor emits: outbound", () => {
    const f = form({
      direction: "outbound",
      name: "Acq Host",
      host: " 10.20.0.15 ",
      port: 7001,
      messageFormatId: "pos-dialect",
      correlationField: "37",
      healthMode: "connect",
      healthSettleMs: 300,
    });
    const c = toConnection(f);
    expect(c.name).toBe("acq_host");
    expect(c.mode).toBe("outbound");
    const cfg = toAdapterConfig(c);
    expect(cfg["adapter"]).toBe("tcp");
    expect(cfg["protocol"]).toBe("iso8583");
    expect(cfg["host"]).toBe("10.20.0.15");
    expect(cfg["port"]).toBe(7001);
    expect(cfg["framing"]).toEqual({ preset: "binary2" });
    expect(cfg["correlation"]).toEqual({ field: "37" });
    expect(cfg["message_format_id"]).toBe("pos-dialect");
    expect(cfg["health_check"]).toEqual({ mode: "connect", settle_ms: 300 });
  });

  it("saves what the editor emits: inbound listens on every address", () => {
    const c = toConnection(
      form({ direction: "inbound", name: "issuer", host: "", port: 8583 }),
    );
    expect(c.mode).toBe("inbound");
    expect(c.host).toBe("0.0.0.0");
    expect(toAdapterConfig(c)["health_check"]).toBeUndefined();
  });
});
