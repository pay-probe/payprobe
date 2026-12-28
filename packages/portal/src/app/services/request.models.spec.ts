import { ScenarioDraft } from "../constructor/scenario.models";
import {
  ConnectionAction,
  RequestDraft,
  SendAnswer,
  actionGroups,
  answerHeadline,
  blankRequest,
  changedFields,
  draftOf,
  expectedText,
  fallbackTarget,
  filterRequests,
  findAction,
  isRequest,
  parseExpected,
  parsePayload,
  payloadSkeleton,
  requestCount,
  requestProblems,
  requestsByConnection,
  scenarioOf,
  sendBlocker,
  snapshot,
} from "./request.models";
import { ServiceInterface, ServiceScenario } from "./service.models";

/** The collection of a service (ADR-0022 phase 3): how requests are listed,
 *  how one is read into the form and written back, and what stops a save or
 *  a send. */
describe("request models", () => {
  const iface = (
    connection: string,
    over: Partial<ServiceInterface> = {},
  ): ServiceInterface => ({
    connection,
    adapter: "tcp",
    type: "tcp/iso8583",
    role: "interface",
    description: "",
    disabled: false,
    default: false,
    address: "",
    channel: "",
    environments: [],
    ...over,
  });
  const scn = (
    id: string,
    name: string,
    connections: string[],
    over: Partial<ServiceScenario> = {},
  ): ServiceScenario => ({
    id,
    name,
    test_class: "component",
    project_id: "prj-default",
    tags: [],
    via: "direct",
    connections,
    request: true,
    target: "tcp_iso8583",
    action: "send_0100",
    checks: 1,
    ...over,
  });
  const action = (
    name: string,
    over: Partial<ConnectionAction> = {},
  ): ConnectionAction => ({
    target: "tcp_iso8583",
    name,
    label: name,
    source: "catalog",
    group: "ISO 8583",
    payload_hint: {},
    params: [],
    response_fields: [],
    ...over,
  });
  const stored = (): ScenarioDraft => ({
    name: "Authorise 10.00",
    description: "approves",
    tags: ["smoke"],
    stop_on_failure: true,
    timeout_ms: 30000,
    test_class: "integration",
    variables: { amount: "000000001000" },
    card_pool: "visa-test",
    edges: [],
    steps: [
      {
        id: "step_007",
        kind: "action",
        target: "tcp_iso8583",
        action: "send_0100",
        payload: { values: { "4": "${vars.amount}" } },
        assertions: [
          { field: "response_code", operator: "eq", expected: "00" },
          { field: "fields.38", operator: "present" },
        ],
        config: { connection: "sw_auth", format: "fmt-visa" } as never,
        on_failure: "stop",
      },
    ],
  });

  describe("the list", () => {
    const interfaces = [
      iface("sw_auth"),
      iface("sw_backup"),
      iface("listen_sw", { role: "stand_in" }),
    ];
    const scenarios = [
      scn("r1", "Authorise", ["sw_auth"]),
      scn("r2", "Reverse", ["sw_auth"], { action: "send_0400" }),
      scn("r3", "Fan out", ["sw_auth", "sw_backup"]),
      scn("s1", "Auth then reverse", ["sw_auth"], { request: false }),
    ];

    it("groups requests by the connection each one reaches, in the service's order", () => {
      const groups = requestsByConnection(scenarios, interfaces);
      expect(groups.map((g) => g.connection)).toEqual([
        "sw_auth",
        "sw_backup",
        "listen_sw",
      ]);
      expect(groups[0].requests.map((r) => r.id)).toEqual(["r1", "r2", "r3"]);
      // a request through a group is listed under each connection it reaches
      expect(groups[1].requests.map((r) => r.id)).toEqual(["r3"]);
      // a connection with no request keeps its group: the first one starts there
      expect(groups[2].requests).toEqual([]);
      expect(groups[2].role).toBe("stand_in");
    });

    it("carries the contract line of a connection, or null", () => {
      const line = {
        title: "Orders API",
        version: "1",
        operations: 8,
        covered: 2,
        with_request: 2,
      };
      const groups = requestsByConnection(
        [],
        [iface("orders", { type: "http", contract: line }), iface("sw_auth")],
      );
      expect(groups[0].contract).toEqual(line);
      // a registry older than contracts sends no field at all
      expect(groups[1].contract).toBeNull();
    });

    it("counts a request once, and never a scenario of several steps", () => {
      expect(requestCount(requestsByConnection(scenarios, interfaces))).toBe(3);
    });

    it("filters by name, action or connection and drops the groups left empty", () => {
      const groups = requestsByConnection(scenarios, interfaces);
      expect(filterRequests(groups, "")).toEqual(groups);
      const byAction = filterRequests(groups, "0400");
      expect(byAction.map((g) => g.connection)).toEqual(["sw_auth"]);
      expect(byAction[0].requests.map((r) => r.id)).toEqual(["r2"]);
      expect(
        filterRequests(groups, "backup fan").map((g) => g.connection),
      ).toEqual(["sw_backup"]);
      expect(filterRequests(groups, "nothing like this")).toEqual([]);
    });
  });

  describe("reading and writing a request", () => {
    it("knows a request from a scenario", () => {
      expect(isRequest(stored())).toBe(true);
      const two = stored();
      two.steps.push({ ...two.steps[0], id: "step_008" });
      expect(isRequest(two)).toBe(false);
      const call = stored();
      call.steps[0].kind = "call";
      expect(isRequest(call)).toBe(false);
    });

    it("reads the one step into the form", () => {
      const d = draftOf(stored());
      expect(d.name).toBe("Authorise 10.00");
      expect(d.connection).toBe("sw_auth");
      expect([d.target, d.action]).toEqual(["tcp_iso8583", "send_0100"]);
      expect(JSON.parse(d.payload)).toEqual({
        values: { "4": "${vars.amount}" },
      });
      expect(d.checks.length).toBe(2);
    });

    it("writes back only what the form edits", () => {
      const base = stored();
      const d = draftOf(base);
      d.name = "  Authorise 25.00 ";
      d.payload = '{"values": {"4": "000000002500"}}';
      d.checks = [
        { field: " response_code ", operator: "eq", expected: "00" },
        { field: "", operator: "eq", expected: "" },
      ];
      const doc = scenarioOf(d, base);
      expect(doc.name).toBe("Authorise 25.00");
      // everything the form has no field for stays as stored
      expect(doc.test_class).toBe("integration");
      expect(doc.variables).toEqual({ amount: "000000001000" });
      expect(doc.card_pool).toBe("visa-test");
      expect(doc.tags).toEqual(["smoke"]);
      const step = doc.steps[0];
      expect(step.id).toBe("step_007");
      expect(step.on_failure).toBe("stop");
      expect(step.config).toEqual({
        connection: "sw_auth",
        format: "fmt-visa",
      } as never);
      expect(step.payload).toEqual({ values: { "4": "000000002500" } });
      // a row with no field is not a check
      expect(step.assertions).toEqual([
        { field: "response_code", operator: "eq", expected: "00" },
      ]);
      // the stored document is not edited in place
      expect(base.name).toBe("Authorise 10.00");
      expect(base.steps[0].assertions.length).toBe(2);
    });

    it("makes a new request a component scenario of one action step", () => {
      const d: RequestDraft = {
        ...blankRequest("sw_auth"),
        name: "Echo",
        target: "tcp_iso8583",
        action: "send_0800",
        checks: [
          { field: "response_code", operator: "present", expected: "x" },
        ],
      };
      const doc = scenarioOf(d, null);
      expect(doc.test_class).toBe("component");
      expect(doc.steps.length).toBe(1);
      expect(doc.steps[0].kind).toBe("action");
      expect(doc.steps[0].config).toEqual({ connection: "sw_auth" } as never);
      // an operator with no value keeps none
      expect(doc.steps[0].assertions).toEqual([
        { field: "response_code", operator: "present" },
      ]);
      expect(isRequest(doc)).toBe(true);
    });

    it("drops the pick when the request goes to the type default", () => {
      const d = { ...draftOf(stored()), connection: "" };
      expect(scenarioOf(d, stored()).steps[0].config).toEqual({
        format: "fmt-visa",
      } as never);
    });
  });

  describe("the payload and the expected value", () => {
    it("takes a JSON object and says why anything else is refused", () => {
      expect(parsePayload("").value).toEqual({});
      expect(parsePayload('{"mti": "0800"}').value).toEqual({ mti: "0800" });
      expect(parsePayload("{mti: 0800}").problem).toContain("not valid JSON");
      expect(parsePayload("[1, 2]").problem).toContain("JSON object");
      expect(parsePayload('"text"').value).toBeNull();
    });

    it("reads an expected value the way the scenario editor does", () => {
      expect(parseExpected("00")).toBe("00"); // not valid JSON: kept as text
      expect(parseExpected("200")).toBe(200);
      expect(parseExpected("true")).toBe(true);
      expect(parseExpected("approved")).toBe("approved");
      expect(expectedText(200)).toBe("200");
      expect(expectedText("00")).toBe("00");
      expect(expectedText(undefined)).toBe("");
    });

    it("builds a payload skeleton from the action's parameters", () => {
      const a = action("send_0100", {
        params: [
          {
            name: "mti",
            type: "enum",
            options: ["0100", "0200"],
            required: true,
          },
          { name: "amount", type: "number", required: true },
          { name: "format", type: "format" },
          { name: "note", type: "string" },
          { name: "retries", type: "number", default: 2 },
        ],
      });
      expect(JSON.parse(payloadSkeleton(a))).toEqual({
        mti: "0100",
        amount: 0,
        retries: 2,
      });
      const hinted = action("categorize", { payload_hint: { text: "string" } });
      expect(JSON.parse(payloadSkeleton(hinted))).toEqual({ text: "" });
    });

    it("starts an action its contract describes from the contract's sample", () => {
      const fromContract = action("updateOrder", {
        source: "connection",
        target: "http",
        operation: "PUT /orders/{orderId}",
        sample: { orderId: "ord_1", amount: 1500 },
        params: [{ name: "dry_run", type: "string", required: true }],
      });
      expect(JSON.parse(payloadSkeleton(fromContract))).toEqual({
        orderId: "ord_1",
        amount: 1500,
      });
      // an empty sample says nothing: the declared parameters still do
      const empty = action("ping", { sample: {}, payload_hint: { x: "s" } });
      expect(JSON.parse(payloadSkeleton(empty))).toEqual({ x: "" });
    });
  });

  describe("what stops a save or a send", () => {
    const offered = [
      action("send_0100"),
      action("authorize", {
        source: "connection",
        target: "http",
        group: "REST",
      }),
    ];
    const good = (): RequestDraft => ({
      ...blankRequest("sw_auth"),
      name: "Authorise",
      target: "tcp_iso8583",
      action: "send_0100",
    });

    it("accepts a complete request", () => {
      expect(requestProblems(good(), offered)).toEqual([]);
    });

    it("names each gap in one sentence", () => {
      expect(requestProblems({ ...good(), name: " " }, offered)).toEqual([
        "Give the request a name.",
      ]);
      expect(requestProblems({ ...good(), action: "" }, offered)[0]).toBe(
        "Pick the action to send.",
      );
      // no list for the connection type: the action is typed
      expect(requestProblems({ ...good(), action: "" }, [])[0]).toBe(
        "Type the action to send.",
      );
      expect(
        requestProblems({ ...good(), action: "send_9999" }, offered)[0],
      ).toContain('does not offer the action "send_9999"');
      // while the list is not known, a stored action is not judged
      expect(requestProblems({ ...good(), action: "send_9999" }, null)).toEqual(
        [],
      );
      expect(
        requestProblems({ ...good(), payload: "{oops" }, offered)[0],
      ).toContain("not valid JSON");
      expect(
        requestProblems(
          {
            ...good(),
            checks: [{ field: "", operator: "eq", expected: "00" }],
          },
          offered,
        ),
      ).toEqual(["Check 1: name the response field to check."]);
    });

    it("lets a request be sent before it has a name, and asks for an environment", () => {
      const problems = requestProblems({ ...good(), name: "" }, offered);
      expect(sendBlocker(problems, [{ name: "uat" }], "uat")).toBe("");
      expect(sendBlocker(problems, null, "")).toContain("Loading");
      expect(sendBlocker(problems, [], "")).toContain("no environment");
      expect(sendBlocker(problems, [{ name: "uat" }], "")).toContain(
        "Pick the environment",
      );
      expect(
        sendBlocker(
          requestProblems({ ...good(), payload: "[]" }, offered),
          [{ name: "uat" }],
          "uat",
        ),
      ).toContain("JSON object");
    });

    it("finds an action by target and name, and groups a picker", () => {
      expect(findAction(offered, "http", "authorize")?.source).toBe(
        "connection",
      );
      expect(findAction(offered, "other", "send_0100")?.name).toBe("send_0100");
      expect(findAction(offered, "http", "nope")).toBeNull();
      expect(actionGroups(offered).map((g) => g.label)).toEqual([
        "ISO 8583",
        "This connection",
      ]);
    });

    it("gives a typed action the step type of the connection's family", () => {
      expect(fallbackTarget("grpc")).toBe("grpc");
      expect(fallbackTarget("mcp")).toBe("mcp");
      expect(fallbackTarget("payshield")).toBe("hsm");
      expect(fallbackTarget("tcp/header_echo")).toBe("hsm");
      expect(fallbackTarget("tcp/iso8583")).toBe("tcp_iso8583");
    });
  });

  describe("unsaved changes", () => {
    it("ignores how the JSON is laid out and spaces around the name", () => {
      const saved = draftOf(stored());
      const same = {
        ...saved,
        name: ` ${saved.name} `,
        payload: JSON.stringify(JSON.parse(saved.payload)),
      };
      expect(snapshot(same)).toBe(snapshot(saved));
      expect(changedFields(same, saved).size).toBe(0);
    });

    it("names the fields that differ from the saved request", () => {
      const saved = draftOf(stored());
      const d = {
        ...saved,
        action: "send_0200",
        payload: '{"values": {"4": "1"}}',
        checks: saved.checks.slice(0, 1),
      };
      expect([...changedFields(d, saved)].sort()).toEqual([
        "action",
        "checks",
        "payload",
      ]);
    });
  });

  describe("the answer", () => {
    const answer = (over: Partial<SendAnswer>): SendAnswer => ({
      ok: true,
      status: "passed",
      mode: "real",
      environment: "uat",
      target: "tcp_iso8583",
      action: "send_0100",
      connection: "sw_auth",
      group: false,
      services: ["switch"],
      request: {},
      response: {},
      assertions: [],
      error: null,
      step_duration_ms: 41,
      duration_ms: 60,
      history_seq: 1,
      ...over,
    });

    it("says the verdict, the checks and the time in one line", () => {
      expect(answerHeadline(answer({}))).toBe("Passed · 41 ms");
      expect(
        answerHeadline(
          answer({
            status: "failed",
            assertions: [
              { field: "a", operator: "eq", passed: true },
              { field: "b", operator: "eq", passed: false },
            ],
          }),
        ),
      ).toBe("Failed · 1 of 2 checks · 41 ms");
      expect(answerHeadline(answer({ status: "error" }))).toBe("Error · 41 ms");
    });

    it("counts one check as one and a loopback answer as under 1 ms", () => {
      expect(
        answerHeadline(
          answer({
            step_duration_ms: 0,
            assertions: [{ field: "a", operator: "eq", passed: true }],
          }),
        ),
      ).toBe("Passed · 1 of 1 check · under 1 ms");
    });
  });
});
