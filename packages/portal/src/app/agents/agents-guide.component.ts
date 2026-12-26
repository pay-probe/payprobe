import { ChangeDetectionStrategy, Component, Input } from "@angular/core";

import { RegistryCatalog } from "../shared/agent-hub-api.service";
import { IconComponent } from "../shared/ui/icon.component";
import { AgChipComponent } from "./chip.component";

/**
 * The guides that ship with the Agents page, one per section, and the tool
 * catalog under the two registry sections. Text only: it reads nothing but the
 * catalog it is handed.
 */
@Component({
  selector: "app-agents-guide",
  standalone: true,
  imports: [IconComponent, AgChipComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (topic === "agent") {
      <details class="fold fold--guide">
        <summary>
          <pp-icon name="help" [size]="14" /> Guide: agents, modes and wakes
        </summary>
        <ol class="guide">
          <li>
            An agent is a versioned definition, not a running process: a role,
            instructions, an allowlist of tools, a mode, limits and what may
            start it.
          </li>
          <li>
            The mode decides what it may do.
            <code>advisor</code> reads only. <code>plan</code> proposes exact
            write calls that a human applies. <code>full</code> executes
            journalled writes inside its write scope and needs a human behind
            the wake or an approved workflow gate.
          </li>
          <li>
            A wake is one bounded run called a heartbeat. Its result, every step
            and every proposed or executed write are listed under the agent, and
            on the run report when the wake was about a run.
          </li>
          <li>
            Wake now needs a role from the agent's
            <code>rbac.invoke</code>, or admin. Editing and publishing need
            admin, or <code>rbac.edit</code> for a version that does not widen
            the grant.
          </li>
          <li>
            Agents with a schedule or an event trigger start by themselves and
            spend tokens. Pause agents stops all of them; a daily budget on the
            spec is a hard stop per agent.
          </li>
          <li>
            An executed write can be reverted from its heartbeat (admin). Rules
            such as "an advisor holds no write tool" are checked by the server
            when you validate or publish.
          </li>
        </ol>
      </details>
    } @else if (topic === "workflow") {
      <details class="fold fold--guide">
        <summary>
          <pp-icon name="help" [size]="14" /> Guide: steps, gates, platform runs
          and triggers
        </summary>
        <ol class="guide">
          <li>
            A workflow is a graph of nodes. Start run needs an admin role. A
            node is ready when the edges into it have fired; a node no edge
            reached is skipped.
          </li>
          <li>
            A <code>condition</code> branches on <code>when: true</code> or
            <code>false</code>. Write a reference as <code>{{ guideRef }}</code
            >; publishing refuses a bare <code>node.field</code> and a reference
            to a node that does not exist.
          </li>
          <li>
            A write or execute <code>tool</code> node and a
            <code>full</code> agent task need an <code>approval</code> node on
            every path to them. An environment label on a tool node narrows its
            write scope; it does not replace the gate.
          </li>
          <li>
            A <span class="mono">run</span> node starts a scenario run or a load
            run, waits for it and hands the verdict to the next nodes (<span
              class="mono"
              >passed</span
            >, <span class="mono">status</span>,
            <span class="mono">run_id</span>). A red run is a result to branch
            on, not a failed node. For a load run
            <span class="mono">passed</span> only means it ran to its end, also
            when someone stopped it by hand: judge
            <span class="mono">summary.errors</span> and
            <span class="mono">summary.p95_ms</span> in a condition.
          </li>
          <li>
            Every path to a run node must cross an
            <span class="mono">approval</span> node on its
            <span class="mono">approved</span> edge. There is no exemption. The
            approver sees the exact request in the inbox, and that request is
            what is sent.
          </li>
          <li>
            The request names registry content by id: scenario ids, a project or
            a set, and one
            <span class="mono">environment_name</span>. Inline environments,
            scenarios and data rows are refused.
          </li>
          <li>
            A <span class="mono">triggers</span> entry starts the workflow on an
            event or a schedule. A triggered run has no roles until a human
            approves a gate. A start is skipped while agents are paused, while a
            run with the same inputs is in flight, at
            <span class="mono">max_active</span> runs in flight, and when the
            event is about a run a workflow started itself.
          </li>
          <li>
            Cancelling the workflow run, or its timeout, stops the platform run
            this node started and nothing else.
          </li>
        </ol>
        <div class="tsub">a run node</div>
        <pre class="pre">{{ guideRunNode }}</pre>
        <div class="tsub">a trigger</div>
        <pre class="pre">{{ guideTrigger }}</pre>
        <div class="muted">
          A nightly regression: create the schedule under Execution, Schedules
          (it starts the run), then give a workflow an event trigger on
          <code>run.failed</code> or <code>run.completed</code>.
        </div>
      </details>
    } @else {
      <details class="fold fold--guide">
        <summary>
          <pp-icon name="help" [size]="14" /> Guide: what approving does
        </summary>
        <ol class="guide">
          <li>
            A workflow run stops at every <code>approval</code> node and waits
            here. Nothing below the gate runs before a decision.
          </li>
          <li>
            Deciding needs one of the roles the gate names, or admin. The
            decider is recorded on the approval.
          </li>
          <li>
            When the gate sits above a platform run, the inbox shows the exact
            request. That request is frozen: what you read is what is sent.
          </li>
          <li>
            Approve moves the run on, acting with your roles below the gate.
            Reject ends the run as rejected, unless the workflow has a
            <code>rejected</code> edge.
          </li>
          <li>
            A gate with a timeout expires by itself and fails the run. Start the
            workflow again.
          </li>
        </ol>
      </details>
    }
    @if (catalog; as c) {
      <details class="fold fold--guide">
        <summary>
          <pp-icon name="list" [size]="14" /> Tool catalog
          <span class="fold__sum">{{ c.tools.length }} tools</span>
        </summary>
        <div class="catalog__grid">
          @for (t of c.tools; track t.name) {
            <div class="tool" [title]="t.description">
              <span class="mono">{{ t.name }}</span>
              <app-ag-chip
                [tone]="
                  t.tier === 'read'
                    ? 'success'
                    : t.tier === 'write'
                      ? 'warning'
                      : 'danger'
                "
                >{{ t.tier }}</app-ag-chip
              >
            </div>
          }
        </div>
      </details>
    }
  `,
  styles: [
    `
      :host {
        display: contents;
      }
      .mono {
        font-family: var(--font-mono, ui-monospace, monospace);
      }
      .muted {
        color: var(--text-muted);
        font-size: 12.5px;
      }
      code {
        font-family: var(--font-mono, ui-monospace, monospace);
        font-size: 12px;
        padding: 1px 5px;
        border-radius: 5px;
        background: var(--bg-muted);
      }
      .fold {
        border: 1px dashed var(--border);
        border-radius: var(--radius-md, 8px);
      }
      .fold > summary {
        display: flex;
        align-items: center;
        gap: 7px;
        padding: 9px 12px;
        cursor: pointer;
        font-weight: 500;
        font-size: 13px;
        color: var(--text-secondary);
        list-style: none;
        user-select: none;
      }
      .fold > summary::-webkit-details-marker {
        display: none;
      }
      .fold > summary::after {
        content: "";
        margin-left: auto;
        width: 7px;
        height: 7px;
        border-right: 2px solid var(--text-muted);
        border-bottom: 2px solid var(--text-muted);
        transform: rotate(-45deg);
        transition: transform 0.14s ease;
      }
      .fold[open] > summary::after {
        transform: rotate(45deg);
      }
      .fold[open] > summary {
        border-bottom: 1px solid var(--border);
      }
      .fold > :not(summary) {
        margin: 12px;
      }
      .fold__sum {
        font-weight: 400;
        color: var(--text-muted);
        font-size: 12.5px;
      }
      .guide {
        margin: 12px;
        padding-left: 20px;
        display: flex;
        flex-direction: column;
        gap: 5px;
        font-size: 13px;
        line-height: 1.45;
      }
      .pre {
        padding: 6px 8px;
        border-radius: 6px;
        background: var(--bg-muted);
        font-size: 12px;
        white-space: pre-wrap;
        word-break: break-word;
      }
      .tsub {
        font-size: 11px;
        font-weight: 600;
        letter-spacing: 0.04em;
        color: var(--text-muted);
        text-transform: uppercase;
      }
      .catalog__grid {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
        gap: 4px 12px;
        font-size: 13px;
      }
      .tool {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: 6px;
      }
    `,
  ],
})
export class AgentsGuideComponent {
  /** Which section's guide to show. */
  @Input({ required: true }) topic: "agent" | "workflow" | "approvals" =
    "agent";
  /** The tool catalog, listed under the agent and workflow guides. */
  @Input() catalog: RegistryCatalog | null = null;

  /** Guide examples (ADR-0020), kept as text so braces need no escaping. */
  readonly guideRunNode = JSON.stringify(
    {
      id: "rerun",
      type: "run",
      kind: "scenario_run",
      timeout_s: 1800,
      request: {
        scenario_ids: "${inputs.scenario_ids}",
        environment_name: "${inputs.environment}",
        label: "rerun after triage",
      },
    },
    null,
    2,
  );
  readonly guideTrigger = JSON.stringify(
    {
      kind: "event",
      event: "run.failed",
      max_active: 3,
      inputs: {
        run_id: "${event.run_id}",
        scenario_ids: "${event.scenario_ids}",
        environment: "${event.environment}",
      },
    },
    null,
    2,
  );

  /** A condition reference, as text so the braces need no escaping. */
  readonly guideRef = "${rerun.passed} == true";
}
