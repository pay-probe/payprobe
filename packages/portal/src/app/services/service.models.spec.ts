import {
  ServiceSummary,
  applyFilter,
  blankDraft,
  blankFilter,
  bodyOf,
  changedFields,
  draftOf,
  draftProblems,
  gaps,
  linkProblem,
  parseTags,
  suggestName,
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
});
