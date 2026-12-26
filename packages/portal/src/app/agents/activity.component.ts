import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  Input,
  Output,
  computed,
  signal,
} from "@angular/core";
import { RouterLink } from "@angular/router";

import {
  HeartbeatSummary,
  RegistryKind,
  RunSummary,
} from "../shared/agent-hub-api.service";
import { IconComponent } from "../shared/ui/icon.component";
import {
  ChipMeta,
  activityMeta,
  ago,
  compact,
  isProblem,
  plural,
  startedBy,
  took,
} from "./agents.model";
import { AgChipComponent } from "./chip.component";

type Show = "all" | "agent" | "workflow" | "problem" | "open";

interface Row {
  key: string;
  kind: RegistryKind;
  name: string;
  version: number;
  status: string;
  meta: ChipMeta;
  /** "woken by schedule", "started by admin" */
  how: string;
  /** "12 steps · 2 proposed · 18k tokens" or "3 of 5 steps" */
  facts: string;
  error: string | null;
  /** `run:<id>` subjects link to the run report */
  runId: string | null;
  at: string;
  when: string;
  took: string;
}

/**
 * Activity: every agent wake and workflow run in one timeline, newest first.
 * The answer to "did anything run, and how did it end" without opening each
 * agent. Pure view: the page's one poll feeds it.
 */
@Component({
  selector: "app-agents-activity",
  standalone: true,
  imports: [RouterLink, IconComponent, AgChipComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="bar">
      <div class="seg" role="group" aria-label="Filter activity">
        @for (f of filters(); track f.key) {
          <button
            type="button"
            class="seg__b"
            [class.on]="show() === f.key"
            (click)="show.set(f.key)"
          >
            {{ f.label }} <span class="seg__n">{{ f.n }}</span>
          </button>
        }
      </div>
      <span class="muted"
        >the latest {{ limit }} wakes and {{ limit }} workflow runs</span
      >
    </div>

    @if (!known) {
      <p class="empty">Loading activity…</p>
    } @else if (!all().length) {
      <div class="empty">
        <pp-icon name="pulse" [size]="22" />
        <strong>Nothing has run yet.</strong>
        <span
          >Wake an agent from the Agents tab, or start a workflow from the
          Workflows tab. Agents with a schedule or an event trigger start by
          themselves once they are published and agents are not paused.</span
        >
      </div>
    } @else if (!rows().length) {
      <div class="empty">
        <strong>Nothing in this filter.</strong>
        <button type="button" class="link" (click)="show.set('all')">
          Show everything
        </button>
      </div>
    } @else {
      <ul class="rows">
        @for (r of rows(); track r.key) {
          <li class="rowi" [class.rowi--bad]="r.meta.tone === 'danger'">
            <span class="ico" [class.ico--wf]="r.kind === 'workflow'">
              <pp-icon
                [name]="r.kind === 'agent' ? 'bot' : 'branch'"
                [size]="15"
              />
            </span>
            <span class="main">
              <span class="head">
                <button
                  type="button"
                  class="name"
                  [attr.title]="'Open ' + r.kind + ' ' + r.name"
                  (click)="open.emit({ kind: r.kind, name: r.name })"
                >
                  {{ r.name }}
                </button>
                <span class="muted">v{{ r.version }}</span>
                <app-ag-chip
                  [tone]="r.meta.tone"
                  [icon]="r.meta.icon"
                  [hint]="r.meta.hint"
                  [pulse]="r.status === 'running'"
                  >{{ r.meta.label }}</app-ag-chip
                >
              </span>
              <span class="sub">
                <span>{{ r.how }}</span>
                @if (r.facts) {
                  <span>· {{ r.facts }}</span>
                }
                @if (r.runId) {
                  <span
                    >· about
                    <a [routerLink]="['/run-monitor', r.runId]"
                      >run {{ r.runId }}</a
                    ></span
                  >
                }
              </span>
              @if (r.error) {
                <span class="err">{{ r.error }}</span>
              }
            </span>
            <span class="time" [attr.title]="r.at">
              <span>{{ r.when }}</span>
              @if (r.took) {
                <span class="muted">took {{ r.took }}</span>
              }
            </span>
          </li>
        }
      </ul>
    }
  `,
  styles: [
    `
      :host {
        display: flex;
        flex-direction: column;
        gap: 10px;
      }
      .bar {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        flex-wrap: wrap;
      }
      .muted {
        color: var(--text-muted);
        font-size: 12px;
      }
      .seg {
        display: flex;
        gap: 4px;
        flex-wrap: wrap;
      }
      .seg__b {
        border: 1px solid var(--border);
        background: transparent;
        color: var(--text-secondary);
        border-radius: var(--radius-full, 999px);
        padding: 4px 11px;
        font: inherit;
        font-size: 12px;
        cursor: pointer;
      }
      .seg__b.on {
        background: color-mix(in srgb, var(--brand) 14%, transparent);
        border-color: var(--brand);
        color: var(--brand);
        font-weight: 600;
      }
      .seg__n {
        opacity: 0.75;
        margin-left: 2px;
      }
      .empty {
        display: flex;
        flex-direction: column;
        align-items: flex-start;
        gap: 4px;
        padding: 16px;
        border: 1px dashed var(--border-strong, var(--border));
        border-radius: var(--radius-lg, 10px);
        color: var(--text-secondary);
        font-size: 13px;
        line-height: 1.45;
      }
      .empty strong {
        color: var(--text-primary);
      }
      .link {
        border: 0;
        background: none;
        padding: 0;
        color: var(--brand);
        font: inherit;
        cursor: pointer;
      }
      .rows {
        list-style: none;
        margin: 0;
        padding: 0;
        border: 1px solid var(--border);
        border-radius: var(--radius-lg, 10px);
        background: var(--bg-surface);
        overflow: hidden;
      }
      .rowi {
        display: grid;
        grid-template-columns: 30px minmax(0, 1fr) max-content;
        gap: 10px;
        align-items: start;
        padding: 9px 12px;
        border-left: 3px solid transparent;
      }
      .rowi + .rowi {
        border-top: 1px solid var(--border);
      }
      .rowi--bad {
        border-left-color: var(--color-danger);
      }
      .ico {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 28px;
        height: 28px;
        border-radius: 8px;
        background: color-mix(in srgb, var(--brand) 12%, transparent);
        color: var(--brand);
      }
      .ico--wf {
        background: color-mix(in srgb, var(--color-info) 14%, transparent);
        color: var(--color-info);
      }
      .main {
        display: flex;
        flex-direction: column;
        gap: 3px;
        min-width: 0;
      }
      .head {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
      }
      .name {
        border: 0;
        background: none;
        padding: 0;
        cursor: pointer;
        color: var(--text-primary);
        font-family: var(--font-mono, ui-monospace, monospace);
        font-weight: 600;
        font-size: 13px;
      }
      .name:hover {
        color: var(--brand);
        text-decoration: underline;
      }
      .sub {
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
        font-size: 12px;
        color: var(--text-secondary);
      }
      .sub a {
        color: var(--brand);
      }
      .err {
        font-size: 12px;
        color: var(--color-danger);
        word-break: break-word;
      }
      .time {
        display: flex;
        flex-direction: column;
        align-items: flex-end;
        font-size: 12px;
        color: var(--text-secondary);
        white-space: nowrap;
      }
    `,
  ],
})
export class AgentsActivityComponent {
  /** How many of each the page poll asks for (shown, so the list is honest). */
  @Input() limit = 100;
  /** False until the first poll answered. */
  @Input() known = false;
  @Input() set heartbeats(v: HeartbeatSummary[]) {
    this.heartbeats$.set(v ?? []);
  }
  @Input() set runs(v: RunSummary[]) {
    this.runs$.set(v ?? []);
  }
  @Input() set now(v: number) {
    this.now$.set(v);
  }

  /** Open the agent or workflow a row belongs to. */
  @Output() readonly open = new EventEmitter<{
    kind: RegistryKind;
    name: string;
  }>();

  readonly show = signal<Show>("all");
  private readonly heartbeats$ = signal<HeartbeatSummary[]>([]);
  private readonly runs$ = signal<RunSummary[]>([]);
  private readonly now$ = signal(Date.now());

  readonly all = computed<Row[]>(() => {
    const now = this.now$();
    const beats: Row[] = this.heartbeats$().map((h) => {
      const tokens = (h.tokens_in ?? 0) + (h.tokens_out ?? 0);
      return {
        key: `h:${h.id}`,
        kind: "agent",
        name: h.agent,
        version: h.version,
        status: h.status,
        meta: activityMeta(h.status),
        how:
          h.wake === "schedule" || h.wake === "event"
            ? `woken by ${startedBy(h.invoked_by)}`
            : `woken by ${startedBy(h.invoked_by)} (${h.wake})`,
        facts: [
          h.n_steps ? plural(h.n_steps, "step") : "",
          h.n_proposed ? `${h.n_proposed} proposed` : "",
          h.n_writes
            ? `${h.n_writes} written${h.reverted_at ? ", reverted" : ""}`
            : "",
          tokens ? `${compact(tokens)} tokens` : "",
        ]
          .filter(Boolean)
          .join(" · "),
        error: h.error,
        runId: h.subject?.startsWith("run:") ? h.subject.slice(4) : null,
        at: h.started_at,
        when: ago(h.started_at, now),
        took: took(h.started_at, h.finished_at),
      };
    });
    const runs: Row[] = this.runs$().map((r) => ({
      key: `r:${r.id}`,
      kind: "workflow",
      name: r.workflow,
      version: r.version,
      status: r.status,
      meta: activityMeta(r.status),
      how: `started by ${startedBy(r.invoked_by)}`,
      facts: `${r.n_done} of ${r.n_nodes} steps`,
      error: r.error,
      runId: null,
      at: r.started_at,
      when: ago(r.started_at, now),
      took: took(r.started_at, r.finished_at),
    }));
    return [...beats, ...runs].sort((a, b) => (a.at < b.at ? 1 : -1));
  });

  readonly filters = computed(() => {
    const all = this.all();
    const open = (r: Row) => r.status === "running" || r.status === "waiting";
    return [
      { key: "all" as Show, label: "All", n: all.length },
      {
        key: "open" as Show,
        label: "In progress",
        n: all.filter(open).length,
      },
      {
        key: "problem" as Show,
        label: "Problems",
        n: all.filter((r) => isProblem(r.status)).length,
      },
      {
        key: "agent" as Show,
        label: "Agent wakes",
        n: all.filter((r) => r.kind === "agent").length,
      },
      {
        key: "workflow" as Show,
        label: "Workflow runs",
        n: all.filter((r) => r.kind === "workflow").length,
      },
    ];
  });

  readonly rows = computed<Row[]>(() => {
    const show = this.show();
    return this.all().filter((r) =>
      show === "all"
        ? true
        : show === "open"
          ? r.status === "running" || r.status === "waiting"
          : show === "problem"
            ? isProblem(r.status)
            : r.kind === show,
    );
  });
}
