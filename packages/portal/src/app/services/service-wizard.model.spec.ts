import { blankDraft } from "./service.models";
import {
  ConnectionChoice,
  WIZARD_STEPS,
  WriteResult,
  blankBuild,
  buildsProblems,
  choiceRows,
  identityFacts,
  identityProblems,
  isBlankBuild,
  nextActions,
  outcome,
  pendingWrites,
  pickedSentence,
  reviewFacts,
  roleOf,
  typeKeyOf,
  writePlan,
} from "./service-wizard.model";

/** The New service wizard (ADR-0022 Decision 50): what each step refuses,
 *  what the last step writes and in which order, and what a retry repeats. */
describe("service wizard model", () => {
  const conn = (over: Partial<ConnectionChoice>): ConnectionChoice => ({
    name: "switch_api",
    adapter: "http",
    mode: "outbound",
    ...over,
  });
  const all = [
    conn({ name: "switch_api", description: "REST front" }),
    conn({ name: "switch_iso", adapter: "tcp", protocol: "iso8583" }),
    conn({ name: "switch_listener", adapter: "tcp", mode: "inbound" }),
    conn({ name: "hsm_a", adapter: "payshield", service: "hsm" }),
  ];
  const draft = (over = {}) => ({
    ...blankDraft(),
    name: "card-switch",
    title: "Card switch",
    ...over,
  });

  it("has four steps and writes nothing before the last", () => {
    expect([...WIZARD_STEPS]).toEqual([
      "Identity",
      "Interfaces",
      "Dependencies and builds",
      "Review and create",
    ]);
  });

  it("tells an interface from a stand-in and names the type as the run does", () => {
    expect(roleOf(all[0])).toBe("interface");
    expect(roleOf(all[2])).toBe("stand_in");
    expect(typeKeyOf(all[0])).toBe("http");
    expect(typeKeyOf(all[1])).toBe("tcp/iso8583");
    expect(typeKeyOf(all[2])).toBe("tcp/iso8583"); // a tcp connection with no protocol
    expect(typeKeyOf(conn({ adapter: "tcp", protocol: "header_echo" }))).toBe(
      "tcp/header_echo",
    );
  });

  it("lists unassigned connections first, all on request, a picked one always", () => {
    const names = (picked: string[], q: string, only: boolean) =>
      choiceRows(all, picked, q, only).map((c) => c.name);
    expect(names([], "", true)).toEqual([
      "switch_api",
      "switch_iso",
      "switch_listener",
    ]);
    expect(names([], "", false)).toEqual([
      "hsm_a",
      "switch_api",
      "switch_iso",
      "switch_listener",
    ]);
    expect(names([], "rest", true)).toEqual(["switch_api"]);
    expect(names([], "iso 8583", true)).toEqual([
      "switch_iso",
      "switch_listener",
    ]);
    // the owner service is searchable when all are shown
    expect(names([], "hsm", false)).toEqual(["hsm_a"]);
    // a picked connection is never filtered away
    expect(names(["hsm_a"], "rest", true)).toEqual(["hsm_a", "switch_api"]);
  });

  it("says what was picked, by role, and what moves", () => {
    expect(pickedSentence(all, [])).toContain("None picked.");
    expect(pickedSentence(all, ["switch_api"])).toBe("1 picked: 1 interface.");
    expect(
      pickedSentence(all, ["switch_api", "switch_iso", "switch_listener"]),
    ).toBe("3 picked: 2 interfaces, 1 stand-in.");
    expect(pickedSentence(all, ["switch_listener", "hsm_a"])).toBe(
      "2 picked: 1 interface, 1 stand-in. 1 moves from another service.",
    );
  });

  it("refuses step 1 for the reasons the registry would", () => {
    expect(identityProblems(blankDraft(), [])).toEqual([
      "Give the service a name.",
    ]);
    expect(identityProblems(draft({ name: "Card Switch" }), [])[0]).toContain(
      "lower-case",
    );
    expect(identityProblems(draft(), ["card-switch"])[0]).toContain(
      "already registered",
    );
    expect(identityProblems(draft(), ["hsm"])).toEqual([]);
    // dependencies belong to step 3: they do not hold step 1
    expect(identityProblems(draft({ dependsOn: ["card-switch"] }), [])).toEqual(
      [],
    );
  });

  it("drops a blank build row and refuses a half filled or repeated one", () => {
    expect(isBlankBuild(blankBuild())).toBe(true);
    expect(isBlankBuild({ ...blankBuild(), version: " " })).toBe(true);
    expect(isBlankBuild({ ...blankBuild(), environment: "uat" })).toBe(false);
    const b = (environment: string, version: string, source = "") => ({
      environment,
      version,
      source,
    });
    const envs = ["sit", "uat"];
    expect(buildsProblems([blankBuild()], envs)).toEqual([]);
    expect(buildsProblems([b("uat", "1.5.0")], envs)).toEqual([]);
    expect(buildsProblems([b("", "1.5.0")], envs)).toEqual([
      "Build 1: pick the environment.",
    ]);
    expect(buildsProblems([b("uat", "")], envs)[0]).toContain(
      "Build 1: Give the version",
    );
    expect(
      buildsProblems([b("uat", "1"), blankBuild(), b("uat", "2")], envs),
    ).toEqual(["Build 3: uat already has a build above."]);
    expect(buildsProblems([b("prod", "1")], envs)).toEqual([
      "Build 1: prod is not a registered environment.",
    ]);
    // while the environments are not known the registry is the judge
    expect(buildsProblems([b("prod", "1")], null)).toEqual([]);
    expect(
      buildsProblems([b("uat", "1", "https://u:p@ci.example/x")], envs)[0],
    ).toContain("holds no credential");
  });

  it("writes the service first, then members, then builds", () => {
    const plan = writePlan(
      draft(),
      all,
      ["hsm_a", "switch_listener", "switch_api"],
      [
        { environment: "uat", version: " 1.5.0 ", source: "" },
        blankBuild(),
        { environment: "sit", version: "1.5.0", source: "" },
      ],
    );
    expect(plan.map((w) => w.id)).toEqual([
      "service",
      "member:switch_api",
      "member:switch_listener",
      "member:hsm_a",
      "build:uat",
      "build:sit",
    ]);
    expect(plan.map((w) => w.kind)).toEqual([
      "service",
      "member",
      "member",
      "member",
      "build",
      "build",
    ]);
    expect(plan[0].label).toBe(
      'Register the service "Card switch" as card-switch',
    );
    expect(plan[1].label).toBe(
      "Put connection switch_api into the service (interface)",
    );
    expect(plan[2].label).toContain("(stand-in)");
    expect(plan[3].label).toBe("Move connection hsm_a from hsm (interface)");
    expect(plan[4].label).toBe("Declare build 1.5.0 for uat");
    // a service with no title is named by its name
    expect(writePlan(draft({ title: " " }), all, [], [])[0].label).toBe(
      'Register the service "card-switch" as card-switch',
    );
    // nothing picked and nothing declared: one write
    expect(writePlan(draft(), all, [], [blankBuild()]).length).toBe(1);
  });

  it("repeats on a retry only what is not done", () => {
    const plan = writePlan(
      draft(),
      all,
      ["switch_api", "switch_iso"],
      [{ environment: "uat", version: "1.5.0", source: "" }],
    );
    const results: Record<string, WriteResult> = {
      service: { state: "done" },
      "member:switch_api": { state: "done" },
      "member:switch_iso": { state: "failed", error: "503" },
      "build:uat": { state: "skipped" },
    };
    expect(pendingWrites(plan, results).map((w) => w.id)).toEqual([
      "member:switch_iso",
      "build:uat",
    ]);
    const o = outcome(plan, results);
    expect(o.created).toBe(true);
    expect(o.done).toBe(2);
    expect(o.failed.map((w) => w.id)).toEqual(["member:switch_iso"]);
    // nothing ran yet: everything is pending and nothing exists
    expect(pendingWrites(plan, {}).length).toBe(4);
    expect(outcome(plan, {}).created).toBe(false);
    // the service itself failed: it is not created, and a retry starts there
    const failed = { service: { state: "failed" as const, error: "409" } };
    expect(outcome(plan, failed).created).toBe(false);
    expect(pendingWrites(plan, failed)[0].id).toBe("service");
  });

  it("offers after Create only what the registry can do now", () => {
    const titles = (assigned: string[]) =>
      nextActions("card-switch", all, assigned).map((a) => a.title);
    expect(titles([])).toEqual([
      "Open the service",
      "Create its first connection",
    ]);
    // a stand-in sends nothing: no request, no contract
    expect(titles(["switch_listener"])).toEqual([
      "Open the service",
      "Create its first connection",
    ]);
    expect(titles(["switch_iso"])).toEqual([
      "Open the service",
      "Write a request",
      "Add another connection",
    ]);
    expect(titles(["switch_iso", "switch_api"])).toEqual([
      "Open the service",
      "Upload its contract",
      "Write a request",
      "Add another connection",
    ]);
    const acts = nextActions("card-switch", all, ["switch_iso", "switch_api"]);
    expect(acts[1].query).toEqual({ contract: "switch_api" });
    expect(acts[2].query).toEqual({
      request: "new",
      connection: "switch_api",
    });
    expect(acts[3].link).toEqual(["/connections"]);
    expect(acts[3].query).toEqual({ service: "card-switch", new: "1" });
    // a connection whose write failed is not offered
    expect(nextActions("card-switch", all, []).length).toBe(2);
  });

  it("lists the identity facts the review shows", () => {
    const facts = identityFacts(
      draft({
        owner: " Switch team ",
        tags: "pci, pci, cards",
        links: [
          { label: "Runbook", url: "https://wiki.example/switch" },
          { label: " ", url: " " },
        ],
      }),
    );
    const v = (k: string) => facts.find((f) => f.k === k)?.v;
    expect(v("Name")).toBe("card-switch");
    expect(v("Owner")).toBe("Switch team");
    expect(v("Contact")).toBe("not set");
    expect(v("Tags")).toBe("pci, cards");
    expect(v("Links")).toBe("Runbook");
    expect(v("Tier")).toBe("standard");
  });

  it("names in the review what the service depends on", () => {
    const dep = (d: ReturnType<typeof draft>) =>
      reviewFacts(d).find((f) => f.k === "Depends on")?.v;
    expect(dep(draft())).toBe("no registered service");
    expect(dep(draft({ dependsOn: ["hsm", "ledger"] }))).toBe("hsm, ledger");
    expect(reviewFacts(draft()).length).toBe(9);
  });
});
