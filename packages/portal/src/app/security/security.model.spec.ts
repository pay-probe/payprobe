import {
  AuthRecord,
  OverviewEnvironment,
  PathInput,
  PathStep,
  abilities,
  isLoopbackHost,
  pathSteps,
  recordNext,
  startCall,
  targetSuggestions,
} from "./security.model";

/** The Security page says what to do next from what it already read
 *  (ADR-0021 phase 1). These are the cases a person meets on the way from an
 *  empty installation to a run, on a trusted stack and in dev mode. */
describe("security page: what to do next", () => {
  const env = (
    name: string,
    classification: OverviewEnvironment["classification"] = null,
  ): OverviewEnvironment => ({
    name,
    label: name,
    description: "",
    classification,
    by: classification ? "root" : null,
    at: null,
    stale: false,
    records: { valid: 0, draft: 0 },
    last_run: null,
  });
  const record = (over: Partial<AuthRecord>): AuthRecord => ({
    id: "r1",
    name: "rec",
    owner: "team",
    environment: "uat",
    targets: [{ scheme: "tcp", host: "host.test", port: 8583 }],
    techniques: [],
    test_card_ranges: [],
    limits: { max_rps: 5, max_requests: 1000, max_duration_s: 300 },
    not_before: "2026-12-27T00:00:00Z",
    not_after: "2027-01-03T00:00:00Z",
    created_by: "anna",
    created_at: "2026-12-27T00:00:00Z",
    approved_by: null,
    approved_at: null,
    revoked_by: null,
    revoked_at: null,
    status: "draft",
    state: "draft",
    content_hash: null,
    ...over,
  });
  const input = (over: Partial<PathInput>): PathInput => ({
    environments: [env("uat", "test")],
    records: [],
    stopped: null,
    untrusted: false,
    roles: ["admin"],
    username: "anna",
    approvers: [],
    ...over,
  });
  const current = (steps: PathStep[]) =>
    steps.filter((s) => s.state === "next" || s.state === "blocked");
  const step = (steps: PathStep[], key: PathStep["key"]) =>
    steps.find((s) => s.key === key)!;

  it("has at most one step to act on, in every case below", () => {
    const cases: Partial<PathInput>[] = [
      { environments: [] },
      { environments: [env("uat")] },
      { environments: [env("uat")], roles: ["operator"] },
      {},
      { roles: ["security"] },
      { records: [record({})] },
      { records: [record({})], roles: ["security"], username: "boris" },
      { records: [record({ state: "approved", status: "approved" })] },
    ];
    for (const c of cases)
      expect(current(pathSteps(input(c))).length).toBeLessThanOrEqual(1);
  });

  it("starts with the environment: an admin is sent to classify, an operator is told to ask", () => {
    const admin = pathSteps(input({ environments: [env("uat")] }));
    expect(step(admin, "environment").state).toBe("next");
    expect(step(admin, "environment").action).toBe("environments");
    expect(step(admin, "record").state).toBe("later");

    const operator = pathSteps(
      input({ environments: [env("uat")], roles: ["operator"] }),
    );
    expect(step(operator, "environment").state).toBe("blocked");
    expect(step(operator, "environment").action).toBeNull();
  });

  it("offers New record once an environment is test, to a creator only", () => {
    expect(step(pathSteps(input({})), "record").action).toBe("new-record");
    const security = step(pathSteps(input({ roles: ["security"] })), "record");
    expect(security.state).toBe("blocked");
    expect(security.action).toBeNull();
  });

  it("trusted: the creator cannot approve and is told whom to ask", () => {
    const named = step(
      pathSteps(
        input({
          records: [record({})],
          roles: ["admin", "security"],
          approvers: ["anna", "boris"],
        }),
      ),
      "approval",
    );
    expect(named.state).toBe("blocked");
    expect(named.todo).toContain("Ask boris.");
    expect(named.action).toBeNull();

    const nobody = step(
      pathSteps(
        input({
          records: [record({})],
          roles: ["admin", "security"],
          approvers: ["anna"],
        }),
      ),
      "approval",
    );
    expect(nobody.todo).toContain("Nobody else has the security role yet");
    expect(nobody.action).toBe("users");
  });

  it("trusted: a second person with the security role is sent to approve", () => {
    const s = step(
      pathSteps(
        input({
          records: [record({})],
          roles: ["security"],
          username: "boris",
        }),
      ),
      "approval",
    );
    expect(s.state).toBe("next");
    expect(s.action).toBe("show-drafts");
  });

  it("does not send anyone to approve a draft whose environment is not test", () => {
    const s = step(
      pathSteps(
        input({
          environments: [env("uat", "test"), env("sit")],
          records: [
            record({ id: "own", created_by: "boris" }),
            record({ id: "other", created_by: "anna", environment: "sit" }),
          ],
          roles: ["security"],
          username: "boris",
          approvers: null,
        }),
      ),
      "approval",
    );
    expect(s.state).toBe("blocked");
    expect(s.todo).toContain("You created this draft");
  });

  it("dev mode: the creator may approve but still needs the security role", () => {
    const without = step(
      pathSteps(input({ records: [record({})], untrusted: true })),
      "approval",
    );
    expect(without.state).toBe("blocked");
    expect(without.action).toBe("users");
    expect(without.todo).toContain("sign out and sign in again");

    const withRole = step(
      pathSteps(
        input({
          records: [record({})],
          untrusted: true,
          roles: ["admin", "security"],
        }),
      ),
      "approval",
    );
    expect(withRole.state).toBe("next");
  });

  it("ends at the run: ready, or blocked by stop all", () => {
    const approved = [record({ state: "approved", status: "approved" })];
    const ready = step(pathSteps(input({ records: approved })), "run");
    expect(ready.state).toBe("next");
    expect(ready.action).toBe("show-approved");
    expect(ready.todo).toContain("who did not approve the record");

    const stopped = step(
      pathSteps(
        input({
          records: approved,
          stopped: { by: "x", at: "2026-12-27T10:00:00Z", seq: 3 },
          roles: ["security"],
        }),
      ),
      "run",
    );
    expect(stopped.state).toBe("blocked");
    expect(stopped.action).toBe("resume");
  });

  it("says under a record what it waits for", () => {
    const ctx = input({ roles: ["security"], username: "boris" });
    expect(recordNext(record({}), ctx).tone).toBe("brand");
    expect(recordNext(record({ created_by: "boris" }), ctx).text).toContain(
      "a second person",
    );
    expect(
      recordNext(record({ environment: "sit" }), {
        ...ctx,
        environments: [env("sit")],
      }).text,
    ).toContain("marks sit as test");
    expect(recordNext(record({ environment: "gone" }), ctx).text).toContain(
      "not in the registry any more",
    );
    expect(
      recordNext(record({ state: "expired", status: "approved" }), ctx).action,
    ).toBe("copy");
    const approved = record({
      state: "approved",
      status: "approved",
      approved_by: "boris",
    });
    expect(recordNext(approved, ctx).text).toContain("other than boris");
    expect(
      recordNext(approved, { ...ctx, untrusted: true }).text,
    ).not.toContain("other than");
    expect(recordNext(record({}), { ...ctx, untrusted: true }).text).toContain(
      "Dev mode refuses tcp://host.test:8583",
    );
  });

  it("names what the roles allow", () => {
    expect(abilities(["operator"]).cannot.length).toBe(2);
    expect(abilities(["admin", "security"]).cannot).toEqual([]);
    expect(abilities([]).can).toEqual(["stop all"]);
  });

  it("offers only the hosts a security run could reach, with this environment's values", () => {
    const docs = [
      { name: "switch", adapter: "tcp", host: "10.0.0.5", port: 7001 },
      {
        name: "switch_uat",
        adapter: "tcp",
        host: "10.0.0.5",
        port: 7001,
        environment_overrides: { uat: { host: "UAT.host.test", port: 7100 } },
      },
      { name: "api", adapter: "http", base_url: "https://api.test/v1" },
      { name: "templated", adapter: "http", base_url: "${vars.base}" },
      { name: "no_port", adapter: "tcp", host: "h", port: 0 },
      {
        name: "listener",
        adapter: "tcp",
        host: "0.0.0.0",
        port: 9000,
        mode: "inbound",
      },
      { name: "off", adapter: "tcp", host: "h", port: 1, disabled: true },
      {
        name: "psp",
        adapter: "http",
        base_url: "https://psp.test",
        external: true,
      },
      { name: "hsm", adapter: "payshield", host: "h", port: 1500 },
      { name: "bus", adapter: "kafka" },
    ];
    const { suggestions, skipped, unreadable } = targetSuggestions(
      docs,
      "uat",
      false,
    );
    const by = (n: string) => suggestions.find((s) => s.connection === n);
    expect(suggestions.map((s) => s.connection).sort()).toEqual([
      "api",
      "psp",
      "switch",
      "switch_uat",
    ]);
    expect(by("switch_uat")!.target).toEqual({
      scheme: "tcp",
      host: "uat.host.test",
      port: 7100,
    });
    expect(by("switch_uat")!.overridden).toBe(true);
    expect(by("switch")!.overridden).toBe(false);
    expect(by("api")!.target).toEqual({
      scheme: "https",
      host: "api.test",
      port: 443,
    });
    expect(by("psp")!.blocked).toContain("never a target");
    expect(skipped).toBe(2);
    expect(unreadable).toBe(2);
    expect(suggestions.every((s) => s.warning === "")).toBe(true);
  });

  it("dev mode warns on every host that is not this machine by its text", () => {
    const { suggestions } = targetSuggestions(
      [
        { name: "sim", adapter: "tcp", host: "127.0.0.1", port: 8583 },
        { name: "far", adapter: "tcp", host: "iso-sim", port: 8583 },
      ],
      "uat",
      true,
    );
    expect(suggestions[0].connection).toBe("sim");
    expect(suggestions[0].warning).toBe("");
    expect(suggestions[1].warning).toContain("Dev mode");
    expect(isLoopbackHost("LOCALHOST")).toBe(true);
    expect(isLoopbackHost("127.0.0.1.evil.test")).toBe(false);
    expect(isLoopbackHost("[::1]")).toBe(true);
  });

  it("writes the start call with the record id", () => {
    const call = startCall("https://pp.test/api/orch", "abc123");
    expect(call).toContain("POST https://pp.test/api/orch/security/runs");
    expect(call).toContain('"record_id": "abc123"');
  });
});
