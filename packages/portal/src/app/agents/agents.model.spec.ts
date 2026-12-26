import {
  DefinitionSummary,
  WorkflowSpec,
} from "../shared/agent-hub-api.service";
import {
  activityByName,
  activityMeta,
  ago,
  everyLabel,
  hasWaitingDraft,
  isProblem,
  matchesFilter,
  nodeCountLine,
  startedBy,
  tabLink,
  tabOf,
  took,
  toolsByTier,
  triggerMeta,
  workflowOutline,
} from "./agents.model";

function def(over: Partial<DefinitionSummary> = {}): DefinitionSummary {
  return {
    kind: "agent",
    name: "observer",
    owner: "ops",
    status: "active",
    builtin: true,
    created_by: "seed",
    created_at: "2026-12-25T10:00:00Z",
    updated_at: "2026-12-25T10:00:00Z",
    active_version: 1,
    latest_version: 1,
    ...over,
  };
}

describe("agents page model", () => {
  it("reads the tab from the route and falls back to Agents", () => {
    expect(tabOf("workflows")).toBe("workflows");
    expect(tabOf(null)).toBe("agents");
    expect(tabOf("nonsense")).toBe("agents");
    expect(tabLink("agents")).toEqual(["/agents"]);
    expect(tabLink("approvals")).toEqual(["/agents", "approvals"]);
  });

  it("puts a trigger into words", () => {
    expect(everyLabel(900)).toBe("every 15 min");
    expect(everyLabel(7200)).toBe("every 2 h");
    expect(everyLabel(45)).toBe("every 45 s");
    expect(everyLabel(86_400)).toBe("every 1 day");
    expect(triggerMeta({ kind: "schedule", daily_at: "02:00" }).label).toBe(
      "daily 02:00 UTC",
    );
    expect(triggerMeta({ kind: "event", event: "run.failed" }).label).toBe(
      "on run.failed",
    );
    expect(triggerMeta({ kind: "manual" }).label).toBe("manual");
  });

  it("says who started a wake or a run", () => {
    expect(startedBy("scheduler")).toBe("its schedule");
    expect(startedBy("event:run.failed")).toBe("event run.failed");
    expect(startedBy("dave")).toBe("dave");
    expect(startedBy("")).toBe("unknown");
  });

  it("writes relative times and durations", () => {
    const now = Date.parse("2026-12-25T12:00:00Z");
    expect(ago("2026-12-25T11:59:40Z", now)).toBe("just now");
    expect(ago("2026-12-25T11:56:00Z", now)).toBe("4 min ago");
    expect(ago("2026-12-25T09:00:00Z", now)).toBe("3 h ago");
    expect(ago("2026-12-23T12:00:00Z", now)).toBe("2 days ago");
    expect(ago(null, now)).toBe("");
    expect(took("2026-12-25T12:00:00Z", "2026-12-25T12:00:40Z")).toBe("40 s");
    expect(took("2026-12-25T12:00:00Z", "2026-12-25T12:01:00Z")).toBe("1 min");
    expect(took("2026-12-25T12:00:00Z", "2026-12-25T12:03:20Z")).toBe(
      "3 min 20 s",
    );
    expect(took("2026-12-25T12:00:00Z", null)).toBe("");
  });

  it("knows every status and never throws on a new one", () => {
    expect(activityMeta("waiting").label).toBe("waiting for approval");
    expect(activityMeta("something_new").label).toBe("something_new");
    expect(isProblem("failed")).toBe(true);
    expect(isProblem("rejected")).toBe(true);
    expect(isProblem("budget_exceeded")).toBe(true);
    expect(isProblem("timed_out")).toBe(true);
    expect(isProblem("done")).toBe(false);
    expect(isProblem("cancelled")).toBe(false);
  });

  it("groups newest-first activity per definition, five dots at most", () => {
    const rows = ["running", "done", "failed", "done", "done", "done"].map(
      (status, i) => ({
        name: "observer",
        status,
        started_at: `2026-12-25T11:5${9 - i}:00Z`,
      }),
    );
    const by = activityByName([
      ...rows,
      { name: "config", status: "waiting", started_at: "2026-12-25T10:00:00Z" },
    ]);
    expect(by.get("observer")?.recent.map((r) => r.status)).toEqual([
      "running",
      "done",
      "failed",
      "done",
      "done",
    ]);
    expect(by.get("observer")?.running).toBe(1);
    expect(by.get("config")?.waiting).toBe(1);
    expect(by.get("nobody")).toBeUndefined();
  });

  it("filters by status and by every word of the search", () => {
    const d = def({
      role: "Ops observer",
      mode: "advisor",
      tools: ["list_runs"],
      triggers: [{ kind: "event", event: "run.failed" }],
    });
    expect(matchesFilter(d, "", "all")).toBe(true);
    expect(matchesFilter(d, "run.failed", "all")).toBe(true);
    expect(matchesFilter(d, "OPS list_runs", "all")).toBe(true);
    expect(matchesFilter(d, "ops missing", "all")).toBe(false);
    expect(matchesFilter(d, "", "draft")).toBe(false);
  });

  it("flags a draft only when it is newer than what runs", () => {
    expect(hasWaitingDraft(def())).toBe(false);
    expect(
      hasWaitingDraft(def({ latest_version: 2, latest_status: "draft" })),
    ).toBe(true);
    // draft-only: the status chip already says draft
    expect(
      hasWaitingDraft(
        def({ active_version: null, latest_status: "draft", status: "draft" }),
      ),
    ).toBe(false);
  });

  it("sorts an allowlist into tiers and names what the catalog lacks", () => {
    const catalog = {
      tools: [
        { name: "list_runs", tier: "read" as const, description: "" },
        { name: "save_table", tier: "write" as const, description: "" },
        { name: "start_load_run", tier: "execute" as const, description: "" },
      ],
      modes: [],
      node_types: [],
      trigger_kinds: [],
    };
    const by = toolsByTier(
      ["list_runs", "save_table", "start_load_run", "made_up"],
      catalog,
    );
    expect(by.read).toEqual(["list_runs"]);
    expect(by.write).toEqual(["save_table"]);
    expect(by.execute).toEqual(["start_load_run"]);
    expect(by.unknown).toEqual(["made_up"]);
    // without a catalog nothing is called unknown
    expect(toolsByTier(["made_up"], null).unknown).toEqual([]);
  });

  it("outlines a workflow callers first, with each step's branches", () => {
    const spec: WorkflowSpec = {
      nodes: [
        { id: "green", type: "condition", expr: "${rerun.passed} == true" },
        { id: "rerun", type: "run", kind: "scenario_run" },
        { id: "gate", type: "approval", roles: ["admin"], timeout_s: 3600 },
      ],
      edges: [
        { from: "gate", to: "rerun", when: "approved" },
        { from: "rerun", to: "green" },
        { from: "green", to: "end", when: "true" },
        { from: "green", to: "end", when: "false" },
      ],
    };
    const steps = workflowOutline(spec);
    expect(steps.map((s) => s.node.id)).toEqual(["gate", "rerun", "green"]);
    expect(steps[0].title).toBe("approval by admin");
    expect(steps[0].detail).toBe("expires after 1 h");
    expect(steps[0].out).toEqual([{ to: "rerun", when: "approved" }]);
    expect(steps[1].title).toBe("scenario run");
    expect(steps[2].out.map((o) => o.when)).toEqual(["true", "false"]);
    expect(nodeCountLine(spec.nodes)).toBe("3 steps · 1 gate · 1 platform run");
  });

  it("outlines a broken spec without throwing", () => {
    expect(workflowOutline(null)).toEqual([]);
    const cyclic: WorkflowSpec = {
      nodes: [
        { id: "a", type: "agent_task", agent: "x" },
        { id: "b", type: "agent_task", agent: "y" },
      ],
      edges: [
        { from: "a", to: "b" },
        { from: "b", to: "a" },
        { from: "a", to: "ghost" },
      ],
    };
    expect(workflowOutline(cyclic).map((s) => s.node.id)).toEqual(["a", "b"]);
    expect(nodeCountLine([{ type: "agent_task" }])).toBe("1 step · no gate");
  });
});
