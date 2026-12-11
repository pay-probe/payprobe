import {
  FormatExportFile,
  FormatImportConflictDetail,
  exportFilename,
  exportNotice,
  importNotice,
  isConflictDetail,
  newCount,
  replaceQuestion,
  skipQuestion,
} from "./message-format-transfer.model";

/** The Message Formats page must name an export file as the server does,
 *  ask the right question when an imported id already exists, and say on the
 *  page what an import wrote and which formats still need their MAC key. */
describe("message format transfer model", () => {
  const detail = (
    conflicts: FormatImportConflictDetail["conflicts"],
    total: number,
  ): FormatImportConflictDetail => ({ message: "", conflicts, total });
  const custom = (name: string) => ({ id: name, name, builtin: false });
  const builtin = (name: string) => ({ id: name, name, builtin: true });

  it("names an export file after the format and its version", () => {
    expect(exportFilename("POS host dialect", "1987", "pos-1")).toBe(
      "POS_host_dialect-1987.json",
    );
    expect(exportFilename("a/b: c", "1.0", "x")).toBe("a_b_c-1.0.json");
    expect(exportFilename("Acme", "", "x")).toBe("Acme.json");
  });

  it("falls back to the id when the name has no ASCII letter or digit", () => {
    expect(exportFilename("ფორმატი", "", "format-1")).toBe("format-1.json");
    expect(exportFilename("…", "", "…")).toBe("message-format.json");
  });

  it("recognises the 409 conflict detail and nothing else", () => {
    expect(isConflictDetail(detail([custom("a")], 2))).toBe(true);
    expect(isConflictDetail("invalid message format file: x")).toBe(false);
    expect(isConflictDetail(null)).toBe(false);
    expect(isConflictDetail({ conflicts: [] })).toBe(false);
  });

  it("asks to replace only what can be replaced", () => {
    const d = detail([custom("Acme"), builtin("ISO8583 1987 (ASCII)")], 4);
    expect(newCount(d)).toBe(2);
    const q = replaceQuestion(d)!;
    expect(q).toContain("1 format in the file already exists here: “Acme”");
    expect(q).toContain("Replace it with the file's version?");
    expect(q).toContain("2 new formats will be created as well.");
    expect(q).toContain("1 entry with a built-in id will be skipped.");
    expect(q).not.toContain("ISO8583 1987");
  });

  it("has no replace question when every conflict is a built-in id", () => {
    expect(replaceQuestion(detail([builtin("x")], 3))).toBeNull();
  });

  it("offers to import only the new formats", () => {
    expect(skipQuestion(detail([custom("a"), custom("b")], 3))).toBe(
      "Import only the 1 format that does not exist yet and keep the 2 existing ones unchanged?",
    );
  });

  it("reports what an import wrote", () => {
    const n = importNotice(
      "formats.json",
      {
        created: ["a", "b"],
        replaced: ["c"],
        skipped: ["d"],
        keys_missing: [],
      },
      (id) => id,
    );
    expect(n).toEqual({
      kind: "ok",
      text: "Import of formats.json: 2 created, 1 replaced, 1 skipped (already exist).",
    });
  });

  it("warns about an imported format that came without its key", () => {
    const n = importNotice(
      "f.json",
      {
        created: ["acme-1"],
        replaced: [],
        skipped: [],
        keys_missing: ["acme-1"],
      },
      () => "Acme",
    );
    expect(n.kind).toBe("warn");
    expect(n.text).toContain("“Acme” came without its key material");
    expect(n.text).toContain("refuses to start");
    expect(n.text).toContain("${key.NAME}");
  });

  it("says when an import wrote nothing", () => {
    const n = importNotice(
      "f.json",
      { created: [], replaced: [], skipped: [], keys_missing: [] },
      (id) => id,
    );
    expect(n.text).toBe("Import of f.json: nothing to import.");
  });

  it("warns when an export left clear key material out", () => {
    const file: FormatExportFile = {
      kind: "payprobe.message-formats",
      version: 1,
      formats: [
        {
          id: "acme-1",
          protocol: "iso8583",
          name: "Acme",
          version: "1",
          description: "",
          definition: {},
        },
      ],
      keys_omitted: [],
    };
    expect(exportNotice("Acme-1.json", file)).toEqual({
      kind: "ok",
      text: "Exported 1 format to Acme-1.json.",
    });
    const warned = exportNotice("Acme-1.json", {
      ...file,
      keys_omitted: ["acme-1"],
    });
    expect(warned.kind).toBe("warn");
    expect(warned.text).toContain("Key material held as clear text in “Acme”");
  });
});
