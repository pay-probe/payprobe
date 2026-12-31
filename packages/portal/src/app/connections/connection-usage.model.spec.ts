import {
  ConnectionUsage,
  MAX_NAMED_USES,
  deleteNotice,
  leftByRename,
  readUsage,
  renameNotice,
  useLines,
} from "./connection-usage.model";

/** ADR-0022 item 24: the registry's delete route asks nothing, so the page
 *  tells the person who uses a connection before a delete and a rename. */
describe("connection usage notices", () => {
  const usage = (...uses: [string, string[]][]): ConnectionUsage => ({
    connection: "sw",
    scenarios: uses.map(([name, how], i) => ({
      id: `sc_${i}`,
      name,
      how: how as ConnectionUsage["scenarios"][number]["how"],
    })),
    total: uses.length,
  });

  describe("readUsage", () => {
    it("reads the registry's answer for the connection asked about", () => {
      const read = readUsage("sw", {
        connection: "sw",
        scenarios: [{ id: "a", name: "Purchase", how: ["pick", "default"] }],
        total: 1,
      });
      expect(read).toEqual({
        connection: "sw",
        scenarios: [{ id: "a", name: "Purchase", how: ["pick", "default"] }],
        total: 1,
      });
    });

    it("is null for anything that is not that answer", () => {
      for (const body of [
        null,
        undefined,
        "ok",
        [],
        {},
        { connection: "sw" },
        { connection: "sw", scenarios: null },
        { connection: "other", scenarios: [] },
        { scenarios: [] },
        { connection: "sw", scenarios: ["Purchase"] },
      ]) {
        expect(readUsage("sw", body)).toBeNull();
      }
    });

    it("drops a way of reaching it that the page does not know", () => {
      const read = readUsage("sw", {
        connection: "sw",
        scenarios: [{ id: "a", name: "A", how: ["pick", "telepathy"] }],
      });
      expect(read?.scenarios[0].how).toEqual(["pick"]);
    });
  });

  describe("useLines", () => {
    it("names the scenario and how it reaches the connection", () => {
      expect(
        useLines(
          usage(
            ["Purchase", ["pick"]],
            ["Bare", ["default"]],
            ["Via group", ["group", "pick"]],
          ).scenarios,
        ),
      ).toEqual([
        "Purchase: a step picks it",
        "Bare: as the default of its type",
        "Via group: through a group it is a member of, a step picks it",
      ]);
    });

    it("names a scenario without a name by its id", () => {
      expect(useLines([{ id: "sc_9", name: "", how: ["pick"] }])).toEqual([
        "sc_9: a step picks it",
      ]);
    });

    it("names five and counts the rest", () => {
      const many = usage(
        ...Array.from(
          { length: 8 },
          (_, i) => [`Case ${i}`, ["pick"]] as [string, string[]],
        ),
      );
      const lines = useLines(many.scenarios);
      expect(lines.length).toBe(MAX_NAMED_USES + 1);
      expect(lines[4]).toBe("Case 4: a step picks it");
      expect(lines[5]).toBe("and 3 more");
    });
  });

  describe("deleteNotice", () => {
    it("says so when no scenario uses the connection", () => {
      const n = deleteNotice("sw", usage());
      expect(n.message).toBe("Delete connection “sw”? No scenario uses it.");
      expect(n.details).toEqual([]);
      expect(n.confirmLabel).toBe("Delete");
    });

    it("counts and lists the scenarios of a connection in use", () => {
      const n = deleteNotice(
        "sw",
        usage(["Purchase", ["pick"]], ["Bare", ["default"]]),
      );
      expect(n.message).toContain("“sw” is used by 2 scenarios.");
      expect(n.message).toContain("their steps no longer reach it");
      expect(n.details).toEqual([
        "Purchase: a step picks it",
        "Bare: as the default of its type",
      ]);
      expect(n.confirmLabel).toBe("Delete anyway");
    });

    it("uses the singular for one scenario", () => {
      const n = deleteNotice("sw", usage(["Purchase", ["pick"]]));
      expect(n.message).toContain("used by 1 scenario.");
      expect(n.message).toContain("its steps no longer reach it");
    });

    it("never reads an unanswered question as unused", () => {
      const n = deleteNotice("sw", null);
      expect(n.message).toContain("Could not check");
      expect(n.message).not.toContain("No scenario uses it");
      expect(n.confirmLabel).toBe("Delete without the check");
    });
  });

  describe("renameNotice", () => {
    it("asks nothing when no scenario names the old name", () => {
      expect(renameNotice("sw", "sw2", usage())).toBeNull();
    });

    it("asks nothing for a scenario that reaches it only as the default", () => {
      // the renamed record carries the default flag, so a bare step still
      // resolves to it
      expect(
        renameNotice("sw", "sw2", usage(["Bare", ["default"]])),
      ).toBeNull();
    });

    it("lists the scenarios whose picks and groups keep the old name", () => {
      const u = usage(
        ["Purchase", ["default", "pick"]],
        ["Bare", ["default"]],
        ["Via group", ["group"]],
      );
      expect(leftByRename(u).map((x) => x.name)).toEqual([
        "Purchase",
        "Via group",
      ]);
      const n = renameNotice("sw", "sw2", u);
      expect(n?.message).toContain("2 scenarios name “sw”.");
      expect(n?.message).toContain("A rename to “sw2” does not repoint them");
      expect(n?.details).toEqual([
        "Purchase: a step picks it",
        "Via group: through a group it is a member of",
      ]);
      expect(n?.confirmLabel).toBe("Rename anyway");
    });

    it("uses the singular for one scenario", () => {
      const n = renameNotice("sw", "sw2", usage(["Purchase", ["pick"]]));
      expect(n?.message).toContain("1 scenario names “sw”.");
      expect(n?.message).toContain("does not repoint it");
    });

    it("says it could not check when the registry did not answer", () => {
      const n = renameNotice("sw", "sw2", null);
      expect(n?.message).toContain("Could not check");
      expect(n?.confirmLabel).toBe("Rename without the check");
    });
  });
});
