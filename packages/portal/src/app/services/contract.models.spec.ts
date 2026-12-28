import {
  AddedRequests,
  CONTRACT_MAX_BYTES,
  ContractOperation,
  ContractUploaded,
  addable,
  addedSentence,
  contractName,
  coveragePercent,
  coverageText,
  coverageTone,
  filterOperations,
  lostRepairs,
  lostSentence,
  methodTone,
  operationGroups,
  serverPathMissing,
  shapeText,
  size,
  stateHint,
  stateLabel,
  stateTone,
  uploadProblem,
  uploadSentence,
} from "./contract.models";

/** The contract of a connection (ADR-0022 phase 4): what the page says about
 *  an upload, an operation and the share of a contract that is called. */
describe("contract models", () => {
  const op = (
    id: string,
    over: Partial<ContractOperation> = {},
  ): ContractOperation => {
    const [method, path] = id.split(" ");
    return {
      id,
      name: id.toLowerCase().replace(/[^a-z0-9]+/g, "_"),
      method,
      path,
      summary: "",
      tag: "",
      deprecated: false,
      params: [],
      body: "none",
      responses: ["200"],
      issue: "",
      offered: true,
      action: null,
      state: "none",
      requests: [],
      scenarios: [],
      ...over,
    };
  };

  const operations = [
    op("GET /orders", {
      tag: "orders",
      summary: "List orders",
      state: "request",
      action: "listOrders",
      requests: [{ id: "r1", name: "List orders" }],
    }),
    op("POST /orders", {
      tag: "orders",
      state: "scenario",
      action: "create",
      scenarios: [{ id: "s1", name: "order flow" }],
      body: "json",
    }),
    op("DELETE /orders/{id}", {
      tag: "orders",
      params: [
        { name: "id", location: "path", required: true, type: "string" },
      ],
    }),
    op("POST /login", { body: "form" }),
    op("GET /files/{file.id}", {
      tag: "files",
      offered: false,
      issue: "The path parameter 'file.id' cannot be referenced.",
    }),
    op("POST /upload", {
      tag: "files",
      body: "other",
      issue: "A body of multipart/form-data is not generated.",
    }),
  ];

  describe("the upload", () => {
    it("takes a JSON or YAML file up to the bound", () => {
      expect(uploadProblem({ name: "orders.json", size: 10 })).toBe("");
      expect(uploadProblem({ name: "orders.YAML", size: 10 })).toBe("");
      expect(
        uploadProblem({ name: "orders.yml", size: CONTRACT_MAX_BYTES }),
      ).toBe("");
    });

    it("names why a file is not sent", () => {
      expect(uploadProblem({ name: "orders.pdf", size: 10 })).toContain(
        ".json, .yaml or .yml",
      );
      expect(uploadProblem({ name: "orders.json", size: 0 })).toContain(
        "empty",
      );
      expect(
        uploadProblem({ name: "orders.json", size: CONTRACT_MAX_BYTES + 1 }),
      ).toContain("2 MB at most");
    });

    it("writes a size as a person reads it", () => {
      expect(size(512)).toBe("512 B");
      expect(size(2048)).toBe("2.0 KB");
      expect(size(3 * 1024 * 1024)).toBe("3.0 MB");
    });

    it("says what an upload did", () => {
      const uploaded = (
        count: number,
        changes: Partial<ContractUploaded["changes"]>,
      ) =>
        ({
          operation_count: count,
          changes: {
            added: [],
            removed: [],
            changed: [],
            added_count: 0,
            removed_count: 0,
            changed_count: 0,
            replaced: false,
            ...changes,
          },
        }) as ContractUploaded;
      expect(uploadSentence(uploaded(8, { added_count: 8 }))).toBe(
        "Read 8 operations.",
      );
      expect(uploadSentence(uploaded(1, {}))).toBe("Read 1 operation.");
      expect(uploadSentence(uploaded(8, { replaced: true }))).toBe(
        "Read 8 operations. Nothing changed since the last upload.",
      );
      expect(
        uploadSentence(
          uploaded(9, {
            replaced: true,
            added_count: 2,
            removed_count: 1,
            changed_count: 3,
          }),
        ),
      ).toBe(
        "Read 9 operations: 2 new, 3 changed, 1 removed since the last upload.",
      );
    });
  });

  describe("what Add did", () => {
    const added = (over: Partial<AddedRequests>): AddedRequests => ({
      actions_added: [],
      requests_created: [],
      existing: 0,
      skipped: [],
      failed: [],
      remaining: 0,
      ...over,
    });
    const made = (n: number) =>
      Array.from({ length: n }, (_, i) => ({
        id: `r${i}`,
        name: `r${i}`,
        operation: `GET /${i}`,
      }));

    it("counts the requests and the actions written", () => {
      expect(
        addedSentence(
          added({ requests_created: made(1), actions_added: ["a"] }),
        ),
      ).toBe("Added 1 request, 1 action written on the connection.");
      expect(
        addedSentence(
          added({
            requests_created: made(3),
            actions_added: ["a", "b"],
            existing: 2,
            skipped: [{ operation: "x", reason: "y" }],
            failed: [{ operation: "z", reason: "w" }],
          }),
        ),
      ).toBe(
        "Added 3 requests, 2 actions written on the connection, 2 already had one, 1 not offered, 1 failed.",
      );
    });

    it("names a repair: actions written again, no new request", () => {
      expect(
        addedSentence(added({ actions_added: ["a", "b"], existing: 2 })),
      ).toBe(
        "2 actions written on the connection again. The requests were already there.",
      );
    });

    it("says so when there was nothing to add", () => {
      expect(addedSentence(added({ existing: 4 }))).toBe(
        "Nothing to add: every picked operation already has a request.",
      );
      expect(
        addedSentence(added({ skipped: [{ operation: "x", reason: "y" }] })),
      ).toBe("No request was added, 1 not offered.");
    });
  });

  describe("the line and the meter", () => {
    it("names a contract by its title and version", () => {
      expect(contractName({ title: "Orders API", version: "1.4.0" })).toBe(
        "Orders API 1.4.0",
      );
      expect(contractName({ title: "", version: "" })).toBe("Contract");
    });

    it("counts the called operations of all", () => {
      expect(coverageText(2, 8)).toBe("2 of 8 operations called");
      expect(coverageText(1, 1)).toBe("1 of 1 operation called");
      expect(coveragePercent(2, 8)).toBe(25);
      expect(coveragePercent(0, 0)).toBe(0);
    });

    it("colours the share: all, some, none", () => {
      expect(coverageTone(8, 8)).toBe("success");
      expect(coverageTone(3, 8)).toBe("warning");
      expect(coverageTone(0, 8)).toBe("danger");
      expect(coverageTone(0, 0)).toBe("neutral");
    });
  });

  describe("one operation", () => {
    it("has one colour a method", () => {
      expect(methodTone("get")).toBe("info");
      expect(methodTone("DELETE")).toBe("danger");
      expect(methodTone("OPTIONS")).toBe("neutral");
    });

    it("says its state in the page's words", () => {
      expect(operations.map(stateLabel)).toEqual([
        "Request",
        "In a scenario",
        "Not called",
        "Not called",
        "Not offered",
        "Not called",
      ]);
      expect(operations.map(stateTone)).toEqual([
        "success",
        "info",
        "warning",
        "warning",
        "neutral",
        "warning",
      ]);
    });

    it("explains the state on hover", () => {
      expect(stateHint(operations[0])).toBe("Called by: List orders");
      expect(stateHint(operations[1])).toContain("a step of: order flow");
      expect(stateHint(operations[2])).toContain("No request and no step");
      expect(stateHint(operations[4])).toContain("file.id");
      const many = op("GET /x", {
        state: "request",
        requests: Array.from({ length: 7 }, (_, i) => ({
          id: `r${i}`,
          name: `n${i}`,
        })),
      });
      expect(stateHint(many)).toBe("Called by: n0, n1, n2, n3, n4 and 2 more");
    });

    it("sums up what an operation takes", () => {
      expect(shapeText(operations[0])).toBe("");
      expect(shapeText(operations[1])).toBe("JSON body");
      expect(shapeText(operations[2])).toBe("1 parameter");
      expect(shapeText(operations[3])).toBe("form body");
      expect(shapeText(operations[5])).toBe("body not generated");
    });

    it("can be added when it is offered and has no request", () => {
      expect(operations.map(addable)).toEqual([
        false,
        true,
        true,
        true,
        false,
        true,
      ]);
    });
  });

  describe("the list", () => {
    it("filters by words in the method, path, summary, tag and name", () => {
      const ids = (q: string) =>
        filterOperations(operations, q, "all").map((o) => o.id);
      expect(ids("")).toEqual(operations.map((o) => o.id));
      expect(ids("post orders")).toEqual(["POST /orders"]);
      expect(ids("LIST")).toEqual(["GET /orders"]);
      expect(ids("files")).toEqual(["GET /files/{file.id}", "POST /upload"]);
      expect(ids("nothing here")).toEqual([]);
    });

    it("filters by state", () => {
      const ids = (state: "open" | "called" | "limited") =>
        filterOperations(operations, "", state).map((o) => o.id);
      expect(ids("open")).toEqual([
        "POST /orders",
        "DELETE /orders/{id}",
        "POST /login",
        "POST /upload",
      ]);
      expect(ids("called")).toEqual(["GET /orders", "POST /orders"]);
      expect(ids("limited")).toEqual(["GET /files/{file.id}", "POST /upload"]);
    });

    it("groups by tag, the untagged last, and counts the called", () => {
      const groups = operationGroups(operations);
      expect(groups.map((g) => g.tag)).toEqual(["files", "orders", ""]);
      expect(groups.map((g) => g.operations.length)).toEqual([2, 3, 1]);
      expect(groups.map((g) => g.covered)).toEqual([0, 2, 0]);
    });
  });

  describe("the server path", () => {
    it("is missing when the base URL does not end with it", () => {
      expect(serverPathMissing("http://orders.test:8080", ["/v1"])).toBe(true);
      expect(serverPathMissing("http://orders.test:8080/v1", ["/v1"])).toBe(
        false,
      );
      expect(serverPathMissing("http://orders.test/v1/", ["/v1"])).toBe(false);
      expect(serverPathMissing("http://orders.test/v2", ["/v1", "/v2"])).toBe(
        false,
      );
    });

    it("is not judged without a path or an address", () => {
      expect(serverPathMissing("http://orders.test", [])).toBe(false);
      expect(serverPathMissing("http://orders.test", ["/"])).toBe(false);
      expect(serverPathMissing("", ["/v1"])).toBe(false);
    });
  });

  describe("actions the connection lost", () => {
    const lost = [
      {
        name: "getOrder",
        sends: "POST /",
        steps: 2,
        requests: [{ id: "scn-1", name: "Read one order" }],
        operation: "GET /orders/{orderId}",
      },
      {
        name: "legacy",
        sends: "GET /",
        steps: 1,
        requests: [],
        operation: null,
      },
    ];

    it("counts the steps and the names", () => {
      expect(lostSentence(lost)).toBe(
        "3 steps name 2 actions this connection does not hold.",
      );
      expect(lostSentence([{ ...lost[1] }])).toBe(
        "1 step names an action this connection does not hold.",
      );
    });

    it("repairs only what an operation of the contract writes again", () => {
      expect(lostRepairs(lost)).toEqual(["GET /orders/{orderId}"]);
      expect(lostRepairs([lost[1]])).toEqual([]);
      expect(
        lostRepairs([lost[0], { ...lost[0], name: "getOrder_2" }]),
      ).toEqual(["GET /orders/{orderId}"]);
    });
  });
});
