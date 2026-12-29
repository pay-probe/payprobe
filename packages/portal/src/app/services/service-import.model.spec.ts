import {
  ACTIONS,
  IMPORT_KIND,
  IMPORT_MAX_BYTES,
  IMPORT_MAX_ENTRIES,
  ImportAction,
  ImportEntry,
  ImportResult,
  POLICIES,
  SAMPLE_FILE,
  actionInfo,
  checkFile,
  doneSentence,
  drift,
  driftLine,
  entryDetail,
  entryLabel,
  importError,
  planBlocker,
  planOfError,
  planSentence,
  shownEntries,
  sizeLabel,
  writeCount,
  writeSentence,
  written,
} from "./service-import.model";

function entry(
  index: number,
  name: string,
  action: ImportAction,
  more: Partial<ImportEntry> = {},
): ImportEntry {
  return { index, name, action, changes: [], problems: [], ...more };
}

function plan(
  entries: ImportEntry[],
  more: Partial<ImportResult> = {},
): ImportResult {
  const counts = {
    create: 0,
    replace: 0,
    skip: 0,
    unchanged: 0,
    conflict: 0,
    invalid: 0,
  };
  for (const e of entries) counts[e.action] += 1;
  return {
    applied: false,
    dry_run: true,
    on_conflict: "fail",
    total: entries.length,
    counts,
    blocked: counts.conflict + counts.invalid,
    entries,
    ...more,
  };
}

function fileOf(services: unknown, more: Record<string, unknown> = {}): string {
  return JSON.stringify({ kind: IMPORT_KIND, version: 1, services, ...more });
}

describe("service import model", () => {
  it("names every action the registry can answer, blockers first", () => {
    expect(ACTIONS.map((a) => a.key)).toEqual([
      "invalid",
      "conflict",
      "create",
      "replace",
      "skip",
      "unchanged",
    ]);
    expect(actionInfo("replace").label).toBe("Replace");
    expect(POLICIES.map((p) => p.key)).toEqual(["fail", "skip", "replace"]);
  });

  it("reads the sample it shows as a services file", () => {
    expect(checkFile(SAMPLE_FILE, SAMPLE_FILE.length)).toEqual({
      problem: "",
      count: 2,
    });
  });

  it("says in one sentence why a text is not a services file", () => {
    const says = (text: string, bytes = text.length) =>
      checkFile(text, bytes).problem;
    expect(says("  ")).toBe("The file is empty.");
    expect(says("{nope")).toBe("The file is not valid JSON.");
    expect(says("[]")).toContain("JSON object");
    expect(says('{"kind":"payprobe.message-formats","formats":[]}')).toContain(
      'the file says "payprobe.message-formats"',
    );
    expect(
      says(JSON.stringify({ kind: IMPORT_KIND, version: 2, services: [] })),
    ).toContain("newer release");
    expect(says(JSON.stringify({ kind: IMPORT_KIND, version: 1 }))).toContain(
      "must be a list",
    );
    expect(says(fileOf([]))).toBe("The file holds no service.");
    expect(says(fileOf([{ name: "hsm" }]), IMPORT_MAX_BYTES + 1)).toContain(
      "at most",
    );
    const many = Array.from({ length: IMPORT_MAX_ENTRIES + 1 }, (_, i) => ({
      name: `s-${i}`,
    }));
    expect(says(fileOf(many))).toContain(`${IMPORT_MAX_ENTRIES} at most`);
    expect(checkFile(fileOf(many.slice(1)), 10).count).toBe(IMPORT_MAX_ENTRIES);
  });

  it("writes a size a person reads", () => {
    expect(sizeLabel(900)).toBe("900 B");
    expect(sizeLabel(1536)).toBe("1.5 KB");
    expect(sizeLabel(IMPORT_MAX_BYTES)).toBe("1.0 MB");
  });

  it("counts what an import writes and says the plan", () => {
    const p = plan([
      entry(0, "card-switch", "create"),
      entry(1, "hsm", "replace", { changes: ["owner"] }),
      entry(2, "fraud", "unchanged"),
      entry(3, "ledger", "skip", { changes: ["tier"] }),
    ]);
    expect(writeCount(p)).toBe(2);
    expect(planSentence(p)).toBe(
      "4 services in the file: 1 new, 1 to replace, 1 kept as registered, 1 the same.",
    );
    expect(planBlocker(p)).toBe("");
    expect(writeSentence(p)).toBe(
      "Import creates 1 service and replaces the fields of 1 registered service in one write; 2 registered services stay as they are.",
    );
    expect(
      writeSentence(plan([entry(0, "a1", "create"), entry(1, "a2", "create")])),
    ).toBe("Import creates 2 services in one write.");
    expect(
      writeSentence(
        plan([entry(0, "a1", "create"), entry(1, "a2", "unchanged")]),
      ),
    ).toContain("1 registered service stays as it is");
  });

  it("blocks a plan that a refused entry or a conflict stops", () => {
    expect(planBlocker(null)).toContain("not read the file");
    const refused = plan([
      entry(0, "card-switch", "create"),
      entry(1, "", "invalid", {
        problems: [{ field: "name", message: "bad" }],
      }),
      entry(2, "hsm", "conflict", { changes: ["owner"] }),
    ]);
    // a refused entry is named first: the file has to change anyway
    expect(planBlocker(refused)).toContain("1 entry is refused");
    const conflict = plan([
      entry(0, "hsm", "conflict", { changes: ["owner"] }),
      entry(1, "fraud", "conflict", { changes: ["tier"] }),
    ]);
    expect(planBlocker(conflict)).toContain("2 registered services differ");
    expect(planSentence(conflict)).toContain("2 conflicts");
  });

  it("blocks a plan with nothing to write", () => {
    const same = plan([
      entry(0, "hsm", "unchanged"),
      entry(1, "fraud", "skip"),
    ]);
    expect(writeCount(same)).toBe(0);
    expect(planBlocker(same)).toContain("nothing to import");
  });

  it("shows an entry by name, or by its place when it has none", () => {
    expect(entryLabel(entry(4, "hsm", "create"))).toBe("hsm");
    expect(entryLabel(entry(4, "", "invalid"))).toBe("services[4]");
  });

  it("says what would change or why an entry is refused", () => {
    expect(entryDetail(entry(0, "hsm", "create"))).toEqual([]);
    expect(
      entryDetail(entry(0, "hsm", "replace", { changes: ["owner", "tier"] })),
    ).toEqual(["Changes: owner, tier"]);
    expect(
      entryDetail(entry(0, "hsm", "conflict", { changes: ["owner"] })),
    ).toEqual(["Differs in: owner"]);
    expect(
      entryDetail(entry(0, "hsm", "skip", { changes: ["owner"] })),
    ).toEqual(["Differs, kept: owner"]);
    expect(
      entryDetail(
        entry(0, "hsm", "invalid", {
          problems: [
            { field: "links.0.url", message: "no credential" },
            { field: "", message: "an entry is a JSON object with a name" },
          ],
        }),
      ),
    ).toEqual([
      "links.0.url: no credential",
      "an entry is a JSON object with a name",
    ]);
  });

  it("filters the review list by action and by text", () => {
    const p = plan([
      entry(0, "card-switch", "create"),
      entry(1, "hsm", "conflict", { changes: ["owner"] }),
      entry(2, "", "invalid", {
        problems: [{ field: "tier", message: "Input should be 'low'" }],
      }),
    ]);
    expect(shownEntries(p, "", "").length).toBe(3);
    expect(shownEntries(p, "conflict", "").map((e) => e.name)).toEqual(["hsm"]);
    expect(shownEntries(p, "", "SWITCH").map((e) => e.name)).toEqual([
      "card-switch",
    ]);
    expect(shownEntries(p, "", "tier").map((e) => e.index)).toEqual([2]);
    expect(shownEntries(p, "create", "hsm")).toEqual([]);
  });

  it("reads the plan out of a blocked apply and nothing out of another error", () => {
    const p = plan([entry(0, "hsm", "conflict", { changes: ["owner"] })]);
    expect(planOfError({ status: 409, error: { detail: p } })).toEqual(p);
    expect(
      planOfError({ status: 422, error: { detail: "not a services file" } }),
    ).toBeNull();
    expect(
      planOfError({ status: 422, error: { detail: [{ msg: "x" }] } }),
    ).toBeNull();
    expect(planOfError({ status: 0 })).toBeNull();
  });

  it("names an older registry, a file too large and the registry's own sentence", () => {
    expect(importError({ status: 405 })).toContain("older than the import");
    expect(importError({ status: 413 })).toContain("too large");
    expect(importError({ status: 0 })).toContain("did not answer");
    expect(
      importError({
        status: 422,
        error: { detail: 'not a services file: "kind"' },
      }),
    ).toBe('not a services file: "kind"');
    expect(importError({ status: 500 })).toContain("HTTP 500");
  });

  it("names what the write handled differently than the review showed", () => {
    const reviewed = plan([
      entry(0, "card-switch", "create"),
      entry(1, "hsm", "unchanged"),
      entry(2, "fraud", "create"),
    ]);
    const applied = plan(
      [
        entry(0, "card-switch", "create"),
        entry(1, "hsm", "replace", { changes: ["owner"] }),
        entry(2, "fraud", "skip", { changes: ["title"] }),
      ],
      { applied: true, dry_run: false, on_conflict: "replace" },
    );
    expect(drift(reviewed, applied).map(driftLine)).toEqual([
      "hsm: reviewed as Same, imported as Replace",
      "fraud: reviewed as New, imported as Kept",
    ]);
    expect(drift(reviewed, { ...reviewed, applied: true })).toEqual([]);
    expect(drift(null, applied)).toEqual([]);
  });

  it("says what an applied import did, also when it wrote nothing", () => {
    const wrote = plan(
      [
        entry(0, "a1", "create"),
        entry(1, "a2", "create"),
        entry(2, "hsm", "replace"),
      ],
      { applied: true },
    );
    expect(doneSentence(wrote)).toBe(
      "2 services created, 1 replaced. The registry holds what the file says.",
    );
    expect(
      doneSentence(plan([entry(0, "hsm", "skip")], { applied: true })),
    ).toContain("Nothing was written");
  });

  it("lists what an applied import wrote", () => {
    const p = plan(
      [
        entry(0, "card-switch", "create"),
        entry(1, "hsm", "replace"),
        entry(2, "fraud", "unchanged"),
      ],
      { applied: true, dry_run: false },
    );
    expect(written(p)).toEqual({ created: ["card-switch"], replaced: ["hsm"] });
  });
});
