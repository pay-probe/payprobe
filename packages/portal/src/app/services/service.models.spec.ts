import {
  ServiceStatusRow,
  ServiceSummary,
  applyFilter,
  blankDraft,
  blankFilter,
  bodyOf,
  changedFields,
  compactStatus,
  draftOf,
  draftProblems,
  gaps,
  linkProblem,
  parseTags,
  runBlocker,
  statusByService,
  statusTitle,
  suggestName,
  verdictIcon,
  verdictRank,
  verdictTone,
} from "./service.models";

/** The Services page (ADR-0022): what the form refuses before the registry
 *  does, what a row warns about, and how the list filters. */
describe("service models", () => {
  const row = (over: Partial<ServiceSummary>): ServiceSummary => ({
    name: "card-switch",
    title: "Card switch",
    description: "",
    owner: "Switch team",
    contact: "",
    tier: "standard",
    lifecycle: "active",
    tags: [],
    links: [],
    depends_on: [],
    interfaces: 1,
    stand_ins: 0,
    scenarios: 1,
    used_by: 0,
    ...over,
  });

  it("suggests a name the registry accepts from a title", () => {
    expect(suggestName("Card Switch (EU)")).toBe("card-switch-eu");
    expect(suggestName("  HSM  farm ")).toBe("hsm-farm");
    expect(suggestName("x")).toBe(""); // one character is not a name
    expect(suggestName("!!!")).toBe("");
    expect(suggestName("a".repeat(80)).length).toBe(63);
  });

  it("names every reason a new service cannot be saved", () => {
    const d = blankDraft();
    expect(draftProblems(d, true, [])).toEqual(["Give the service a name."]);
    d.name = "Card Switch";
    expect(draftProblems(d, true, [])[0]).toContain("lower-case");
    d.name = "card-switch";
    expect(draftProblems(d, true, ["card-switch"])[0]).toContain(
      "already registered",
    );
    expect(draftProblems(d, true, [])).toEqual([]);
    d.dependsOn = ["card-switch"];
    expect(draftProblems(d, true, [])).toEqual([
      "A service cannot depend on itself.",
    ]);
  });

  it("does not check the name of a saved service: it cannot change", () => {
    const d = { ...blankDraft(), name: "Legacy Name" };
    expect(draftProblems(d, false, ["Legacy Name"])).toEqual([]);
  });

  it("refuses a link that is not http or https, or that carries a credential", () => {
    expect(linkProblem({ label: "", url: "" })).toBe(""); // an empty row is dropped
    expect(
      linkProblem({ label: "Runbook", url: "https://wiki.example.org/x" }),
    ).toBe("");
    expect(linkProblem({ label: "Runbook", url: "" })).toContain("URL");
    expect(linkProblem({ label: "", url: "https://a.example.org" })).toContain(
      "label",
    );
    expect(linkProblem({ label: "x", url: "javascript:alert(1)" })).toContain(
      "http and https",
    );
    expect(
      linkProblem({ label: "x", url: "https://user:pw@a.example.org" }),
    ).toContain("no credential");
    expect(linkProblem({ label: "x", url: "not a url" })).toBe(
      "Not a valid URL.",
    );
  });

  it("sends trimmed fields, unique tags and no empty link row", () => {
    const d = {
      ...blankDraft(),
      title: "  Card switch ",
      tags: "pci, iso8583 , pci,",
      links: [
        { label: " Spec ", url: " https://a.example.org " },
        { label: "", url: "" },
      ],
    };
    const body = bodyOf(d);
    expect(body.title).toBe("Card switch");
    expect(body.tags).toEqual(["pci", "iso8583"]);
    expect(body.links).toEqual([
      { label: "Spec", url: "https://a.example.org" },
    ]);
    expect(parseTags(" , ")).toEqual([]);
  });

  it("marks only the fields that differ from the saved record", () => {
    const saved = draftOf(row({ depends_on: ["hsm"], tags: ["pci"] }));
    const d = { ...saved, owner: "Core banking", dependsOn: [] };
    expect([...changedFields(d, saved)].sort()).toEqual(["dependsOn", "owner"]);
    expect(changedFields({ ...saved, tags: " pci " }, saved).size).toBe(0);
  });

  it("warns about a service with no connection or no scenario, never a retired one", () => {
    expect(gaps(row({}))).toEqual([]);
    expect(gaps(row({ scenarios: 0 }))).toEqual(["no scenario"]);
    expect(gaps(row({ interfaces: 0, stand_ins: 0, scenarios: 0 }))).toEqual([
      "no connection",
      "no scenario",
    ]);
    expect(gaps(row({ interfaces: 0, stand_ins: 1 }))).toEqual([]);
    expect(
      gaps(row({ lifecycle: "retired", interfaces: 0, scenarios: 0 })),
    ).toEqual([]);
  });

  it("warns about the operations of a contract that nothing calls", () => {
    expect(gaps(row({ operations: 8, operations_covered: 8 }))).toEqual([]);
    expect(gaps(row({ operations: 8, operations_covered: 5 }))).toEqual([
      "3 operations not called",
    ]);
    expect(gaps(row({ operations: 1, operations_covered: 0 }))).toEqual([
      "1 operation not called",
    ]);
    // a registry older than contracts sends neither count
    expect(gaps(row({ operations: undefined }))).toEqual([]);
  });

  it("filters by owner, tier, lifecycle, tag and words, and hides retired by default", () => {
    const list = [
      row({ name: "a", tags: ["pci"], tier: "critical" }),
      row({ name: "b", owner: "Core banking", title: "Ledger database" }),
      row({ name: "c", lifecycle: "retired" }),
    ];
    const names = (f: Partial<ReturnType<typeof blankFilter>>) =>
      applyFilter(list, { ...blankFilter(), ...f }).map((s) => s.name);
    expect(names({})).toEqual(["a", "b"]);
    expect(names({ showRetired: true })).toEqual(["a", "b", "c"]);
    expect(names({ lifecycle: "retired" })).toEqual(["c"]);
    expect(names({ owner: "Core banking" })).toEqual(["b"]);
    expect(names({ tier: "critical" })).toEqual(["a"]);
    expect(names({ tag: "pci" })).toEqual(["a"]);
    expect(names({ query: "ledger core" })).toEqual(["b"]);
    expect(names({ query: "nothing-like-this" })).toEqual([]);
  });

  // -- the status board (ADR-0022 Decision 15) -------------------------------
  const st = (over: Partial<ServiceStatusRow>): ServiceStatusRow => ({
    service: "card-switch",
    environment: "uat",
    run_id: "1a2b3c4d5e6f",
    verdict: "passed",
    finished_at: "2026-12-27T10:00:00+00:00",
    ...over,
  });

  it("groups the board by service, environments in name order", () => {
    const board = statusByService([
      st({ environment: "uat" }),
      st({ service: "fraud-api", environment: "sit" }),
      st({ environment: "sit" }),
    ]);
    expect([...board.keys()]).toEqual(["card-switch", "fraud-api"]);
    expect(board.get("card-switch")!.map((r) => r.environment)).toEqual([
      "sit",
      "uat",
    ]);
    expect(board.get("no-such-service")).toBeUndefined();
  });

  it("ranks verdicts as the orchestrator does, an unknown one with error", () => {
    const ranks = ["passed", "blocked", "error", "failed"].map(verdictRank);
    expect(ranks).toEqual([0, 1, 2, 3]);
    expect(verdictRank("something-new")).toBe(verdictRank("error"));
  });

  it("gives every verdict a tone and an icon of its own shape", () => {
    expect(verdictTone("passed")).toBe("success");
    expect(verdictTone("blocked")).toBe("warning");
    expect(verdictTone("failed")).toBe("danger");
    expect(verdictTone("error")).toBe("danger");
    expect(verdictTone("something-new")).toBe("danger");
    const icons = ["passed", "blocked", "error", "failed"].map(verdictIcon);
    expect(new Set(icons).size).toBe(4); // never color alone
  });

  it("keeps the worst verdict in a narrow row and counts the rest", () => {
    const rows = [
      st({ environment: "a", verdict: "passed" }),
      st({ environment: "b", verdict: "passed" }),
      st({ environment: "c", verdict: "passed" }),
      st({ environment: "d", verdict: "failed" }),
      st({ environment: "e", verdict: "blocked" }),
    ];
    const short = compactStatus(rows, 3);
    expect(short.shown.map((r) => r.environment)).toEqual(["d", "e", "a"]);
    expect(short.hidden).toBe(2);
    expect(compactStatus(rows.slice(0, 2), 3).hidden).toBe(0);
    expect(rows.map((r) => r.environment).join("")).toBe("abcde"); // input untouched
  });

  it("says environment, verdict, age and run in a chip's tooltip", () => {
    const now = new Date("2026-12-27T13:00:00+00:00").getTime();
    const title = statusTitle(st({ verdict: "failed" }), now);
    expect(title).toContain("uat: failed 3h ago.");
    expect(title).toContain("Run 1a2b3c4d.");
    // a row with no finish time still reads as a sentence
    expect(statusTitle(st({ finished_at: null }), now)).toContain(
      "uat: passed. ",
    );
  });

  it("says why a service cannot be run", () => {
    const envs = [{ name: "uat" }];
    expect(runBlocker(0, envs, "uat")).toContain(
      "No request or scenario covers",
    );
    expect(runBlocker(3, null, "")).toContain("Loading");
    expect(runBlocker(3, [], "")).toContain("no environment");
    expect(runBlocker(3, envs, "")).toContain("Pick the environment");
    expect(runBlocker(3, envs, "uat")).toBe("");
  });
});
