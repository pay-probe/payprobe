import {
  ChangeDetectionStrategy,
  Component,
  Input,
  computed,
  signal,
} from "@angular/core";

import {
  AgentSpec,
  RegistryCatalog,
  RegistryKind,
  WorkflowSpec,
} from "../shared/agent-hub-api.service";
import { IconComponent } from "../shared/ui/icon.component";
import {
  ChipMeta,
  MODE_META,
  OutlineStep,
  compact,
  nodeCountLine,
  spanLabel,
  toolsByTier,
  triggerMeta,
  workflowOutline,
} from "./agents.model";
import { AgChipComponent } from "./chip.component";

const TIER_HINT = {
  read: "Reads platform state. Never changes anything.",
  write: "Changes the registry. Every write is journalled and can be reverted.",
  execute: "Starts something on the platform (load, playground, training).",
  unknown: "Not in the tool catalog. Publishing refuses an unknown tool.",
};

/**
 * A spec, read without the JSON: for an agent what it may do, what starts it
 * and its limits; for a workflow its steps in order with their branches.
 * Read-only on purpose: editing stays in the JSON draft below (the workflow
 * canvas is an open decision of ADR-0010, not this view).
 */
@Component({
  selector: "app-spec-glance",
  standalone: true,
  imports: [IconComponent, AgChipComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (agent(); as s) {
      <div class="facts">
        <div class="fact fact--wide">
          <div class="fact__k">What it is for</div>
          <div class="fact__v">{{ s.role || "No role written." }}</div>
        </div>

        <div class="fact">
          <div class="fact__k">Mode</div>
          <div class="fact__v">
            @if (mode(); as m) {
              <app-ag-chip [tone]="m.tone" [icon]="m.icon">{{
                m.label
              }}</app-ag-chip>
              <span class="say">{{ m.hint }}</span>
            }
          </div>
        </div>

        <div class="fact">
          <div class="fact__k">What starts it</div>
          <div class="fact__v">
            @if (triggers().length) {
              <div class="chips">
                @for (t of triggers(); track $index) {
                  <app-ag-chip
                    [tone]="t.tone"
                    [icon]="t.icon"
                    [hint]="t.hint"
                    >{{ t.label }}</app-ag-chip
                  >
                }
              </div>
            } @else {
              <span class="say"
                >No trigger is declared. An invoker can still wake it by hand
                from this page.</span
              >
            }
          </div>
        </div>

        <div class="fact fact--wide">
          <div class="fact__k">
            Tools it may call
            <span class="count">{{ s.tools?.length ?? 0 }}</span>
          </div>
          <div class="fact__v">
            @for (g of tiers(); track g.key) {
              <div class="tier">
                <app-ag-chip [tone]="g.tone" [icon]="g.icon" [hint]="g.hint"
                  >{{ g.key }} {{ g.tools.length }}</app-ag-chip
                >
                <span class="tools">
                  @for (
                    t of expanded() ? g.tools : g.tools.slice(0, 8);
                    track t
                  ) {
                    <code>{{ t }}</code>
                  }
                  @if (!expanded() && g.tools.length > 8) {
                    <button
                      type="button"
                      class="link"
                      (click)="expanded.set(true)"
                    >
                      +{{ g.tools.length - 8 }} more
                    </button>
                  }
                </span>
              </div>
            } @empty {
              <span class="say"
                >No tools. It can only answer from its instructions and the wake
                input.</span
              >
            }
          </div>
        </div>

        <div class="fact">
          <div class="fact__k">Where it may write</div>
          <div class="fact__v">
            @if (s.mode === "advisor") {
              <span class="say">Nowhere. An advisor has no write tier.</span>
            } @else {
              <div class="kv">
                <span>projects</span>
                <span>
                  @for (p of s.write_scope?.projects ?? []; track p) {
                    <code>{{ p === "*" ? "any" : p }}</code>
                  } @empty {
                    <em>none</em>
                  }
                </span>
                <span>environments</span>
                <span>
                  @for (e of s.write_scope?.environments ?? []; track e) {
                    <code>{{ e === "*" ? "any" : e }}</code>
                  } @empty {
                    <em>none</em>
                  }
                </span>
              </div>
            }
          </div>
        </div>

        <div class="fact">
          <div class="fact__k">Limits per wake and per day</div>
          <div class="fact__v">
            <div class="kv">
              <span>steps</span>
              <span>{{ s.limits?.max_steps ?? "hub default" }}</span>
              <span>tokens</span>
              <span>{{ limitTokens() }}</span>
              <span>wall clock</span>
              <span>{{ wallClock() }}</span>
              <span>daily budget</span>
              <span [class.warn]="!s.budget?.daily_tokens">{{ budget() }}</span>
            </div>
          </div>
        </div>

        <div class="fact">
          <div class="fact__k">Who may use it</div>
          <div class="fact__v">
            <div class="kv">
              <span>wake</span>
              <span>
                @for (r of s.rbac?.invoke ?? []; track r) {
                  <code>{{ r }}</code>
                } @empty {
                  <em>admin only</em>
                }
              </span>
              <span>edit</span>
              <span>
                @for (r of s.rbac?.edit ?? []; track r) {
                  <code>{{ r }}</code>
                } @empty {
                  <em>admin only</em>
                }
              </span>
            </div>
          </div>
        </div>

        <div class="fact">
          <div class="fact__k">Model</div>
          <div class="fact__v">
            <code>{{ s.model || "hub default" }}</code>
            @if (s.temperature !== undefined && s.temperature !== null) {
              <span class="say">temperature {{ s.temperature }}</span>
            }
          </div>
        </div>

        <div class="fact fact--wide">
          <div class="fact__k">Instructions</div>
          <div class="fact__v">
            <p class="instr" [class.instr--all]="expanded()">
              {{ s.instructions }}
            </p>
            @if ((s.instructions?.length ?? 0) > 260) {
              <button
                type="button"
                class="link"
                (click)="expanded.set(!expanded())"
              >
                {{ expanded() ? "Show less" : "Show all" }}
              </button>
            }
          </div>
        </div>
      </div>
    } @else if (workflow(); as w) {
      <div class="facts">
        <div class="fact fact--wide">
          <div class="fact__k">What it does</div>
          <div class="fact__v">
            {{ w.description || "No description written." }}
            <span class="say">{{ countLine() }}</span>
          </div>
        </div>

        <div class="fact">
          <div class="fact__k">What starts it</div>
          <div class="fact__v">
            <div class="chips">
              <app-ag-chip
                tone="neutral"
                icon="user"
                hint="An admin starts it from this page with Start run."
                >manual</app-ag-chip
              >
              @for (t of triggers(); track $index) {
                <app-ag-chip [tone]="t.tone" [icon]="t.icon" [hint]="t.hint">{{
                  t.label
                }}</app-ag-chip>
              }
            </div>
            @if (triggers().length) {
              <span class="say"
                >A run started by a trigger holds no roles until a human
                approves a gate in it.</span
              >
            }
          </div>
        </div>

        <div class="fact">
          <div class="fact__k">Inputs</div>
          <div class="fact__v">
            <div class="kv">
              @for (i of inputs(); track i.name) {
                <code>{{ i.name }}</code>
                <span>{{ i.what }}</span>
              } @empty {
                <em>none</em>
              }
            </div>
          </div>
        </div>

        <div class="fact fact--wide">
          <div class="fact__k">
            Steps, in the order they run
            <span class="count">{{ steps().length }}</span>
          </div>
          <ol class="steps">
            @for (st of steps(); track st.node.id; let i = $index) {
              <li class="step" [class.step--gate]="st.node.type === 'approval'">
                <span class="step__n">{{ i + 1 }}</span>
                <span
                  class="step__ico"
                  [class]="'step__ico tone-' + st.meta.tone"
                >
                  <pp-icon [name]="st.meta.icon" [size]="15" />
                </span>
                <span class="step__body">
                  <span class="step__head">
                    <code class="step__id">{{ st.node.id }}</code>
                    <span class="step__title">{{ st.title }}</span>
                    <span class="step__kind" [attr.title]="st.meta.hint">{{
                      st.meta.label
                    }}</span>
                  </span>
                  @if (st.detail) {
                    <span class="step__detail">{{ st.detail }}</span>
                  }
                  <span class="step__out">
                    @for (o of st.out; track $index) {
                      <span class="edge">
                        @if (o.when) {
                          <span
                            class="edge__when"
                            [class.edge__when--no]="
                              o.when === 'rejected' || o.when === 'false'
                            "
                            >{{ o.when }}</span
                          >
                        }
                        <pp-icon name="chevron-right" [size]="12" />
                        <code>{{ o.to }}</code>
                      </span>
                    } @empty {
                      <span class="edge edge--end">last step</span>
                    }
                  </span>
                </span>
              </li>
            } @empty {
              <li class="say">This workflow has no nodes yet.</li>
            }
          </ol>
        </div>
      </div>
    }
  `,
  styles: [
    `
      :host {
        display: block;
      }
      .facts {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 10px;
      }
      .fact {
        border: 1px solid var(--border);
        border-radius: var(--radius-md, 8px);
        padding: 10px 12px;
        background: var(--bg-subtle, transparent);
        min-width: 0;
      }
      .fact--wide {
        grid-column: 1 / -1;
      }
      .fact__k {
        font-size: 11px;
        font-weight: 600;
        letter-spacing: 0.04em;
        text-transform: uppercase;
        color: var(--text-muted);
        margin-bottom: 6px;
        display: flex;
        align-items: center;
        gap: 6px;
      }
      .count {
        padding: 0 6px;
        border-radius: 999px;
        background: var(--bg-muted);
        color: var(--text-secondary);
        letter-spacing: 0;
      }
      .fact__v {
        font-size: 13px;
        line-height: 1.45;
        display: flex;
        flex-direction: column;
        gap: 6px;
        align-items: flex-start;
      }
      .say {
        color: var(--text-secondary);
        font-size: 12.5px;
      }
      .chips {
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
      }
      code {
        font-family: var(--font-mono, ui-monospace, monospace);
        font-size: 12px;
        padding: 1px 6px;
        border-radius: 5px;
        background: var(--bg-muted);
        color: var(--text-primary);
      }
      em {
        color: var(--text-muted);
        font-style: normal;
      }
      .warn {
        color: var(--color-warning);
      }
      .tier {
        display: grid;
        grid-template-columns: 96px minmax(0, 1fr);
        gap: 8px;
        align-items: start;
        width: 100%;
      }
      .tools {
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
        align-items: center;
      }
      .kv {
        display: grid;
        grid-template-columns: max-content minmax(0, 1fr);
        gap: 4px 12px;
        width: 100%;
      }
      .kv > span:nth-child(odd) {
        color: var(--text-muted);
      }
      .kv > span:nth-child(even) {
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
      }
      .instr {
        margin: 0;
        white-space: pre-wrap;
        color: var(--text-secondary);
        display: -webkit-box;
        -webkit-line-clamp: 4;
        -webkit-box-orient: vertical;
        overflow: hidden;
      }
      .instr--all {
        display: block;
      }
      .link {
        border: 0;
        background: none;
        padding: 0;
        color: var(--brand);
        font: inherit;
        font-size: 12.5px;
        cursor: pointer;
      }
      .steps {
        list-style: none;
        margin: 0;
        padding: 0;
        display: flex;
        flex-direction: column;
      }
      .step {
        display: grid;
        grid-template-columns: 18px 30px minmax(0, 1fr);
        gap: 8px;
        align-items: start;
        padding: 7px 8px;
        border-radius: 8px;
        position: relative;
      }
      .step + .step::before {
        content: "";
        position: absolute;
        left: 48px;
        top: -5px;
        height: 12px;
        border-left: 1px dashed var(--border-strong, var(--border));
      }
      .step--gate {
        background: color-mix(in srgb, var(--color-warning) 9%, transparent);
      }
      .step__n {
        font-size: 11px;
        color: var(--text-muted);
        padding-top: 7px;
        text-align: right;
      }
      .step__ico {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 30px;
        height: 30px;
        border-radius: 8px;
        background: var(--bg-muted);
      }
      .tone-success {
        color: var(--color-success);
      }
      .tone-warning {
        color: var(--color-warning);
      }
      .tone-danger {
        color: var(--color-danger);
      }
      .tone-info {
        color: var(--color-info);
      }
      .tone-brand {
        color: var(--brand);
      }
      .tone-neutral {
        color: var(--text-secondary);
      }
      .step__body {
        display: flex;
        flex-direction: column;
        gap: 3px;
        min-width: 0;
      }
      .step__head {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        align-items: baseline;
      }
      .step__title {
        font-weight: 600;
        font-size: 13px;
      }
      .step__kind {
        font-size: 11.5px;
        color: var(--text-muted);
      }
      .step__detail {
        font-family: var(--font-mono, ui-monospace, monospace);
        font-size: 12px;
        color: var(--text-secondary);
        word-break: break-word;
      }
      .step__out {
        display: flex;
        flex-wrap: wrap;
        gap: 4px 10px;
      }
      .edge {
        display: inline-flex;
        align-items: center;
        gap: 3px;
        font-size: 12px;
        color: var(--text-muted);
      }
      .edge__when {
        color: var(--color-success);
        font-weight: 600;
      }
      .edge__when--no {
        color: var(--color-danger);
      }
      .edge--end {
        font-style: italic;
      }
      @media (max-width: 900px) {
        .facts {
          grid-template-columns: 1fr;
        }
      }
    `,
  ],
})
export class SpecGlanceComponent {
  @Input({ required: true }) set kind(v: RegistryKind) {
    this.kind$.set(v);
  }
  @Input() set spec(v: AgentSpec | WorkflowSpec | null) {
    this.spec$.set(v);
    this.expanded.set(false);
  }
  @Input() set catalog(v: RegistryCatalog | null) {
    this.catalog$.set(v);
  }

  readonly expanded = signal(false);
  private readonly kind$ = signal<RegistryKind>("agent");
  private readonly spec$ = signal<AgentSpec | WorkflowSpec | null>(null);
  private readonly catalog$ = signal<RegistryCatalog | null>(null);

  readonly agent = computed<AgentSpec | null>(() =>
    this.kind$() === "agent" ? (this.spec$() as AgentSpec | null) : null,
  );
  readonly workflow = computed<WorkflowSpec | null>(() =>
    this.kind$() === "workflow" ? (this.spec$() as WorkflowSpec | null) : null,
  );

  readonly mode = computed<ChipMeta | null>(() => {
    const m = this.agent()?.mode;
    return m ? (MODE_META[m] ?? null) : null;
  });

  readonly triggers = computed<ChipMeta[]>(() => {
    const spec = this.spec$();
    const list = (spec?.triggers ?? []) as Parameters<typeof triggerMeta>[0][];
    // a workflow always starts by hand too; an agent lists `manual` itself
    return list
      .filter(
        (t) => this.kind$() === "agent" || t.kind !== ("manual" as string),
      )
      .map(triggerMeta);
  });

  readonly tiers = computed(() => {
    const by = toolsByTier(this.agent()?.tools, this.catalog$());
    return (
      [
        { key: "read", tone: "success", icon: "eye", tools: by.read },
        { key: "write", tone: "warning", icon: "pencil", tools: by.write },
        { key: "execute", tone: "danger", icon: "play", tools: by.execute },
        { key: "unknown", tone: "danger", icon: "help", tools: by.unknown },
      ] as const
    )
      .filter((g) => g.tools.length)
      .map((g) => ({ ...g, hint: TIER_HINT[g.key] }));
  });

  readonly steps = computed<OutlineStep[]>(() =>
    workflowOutline(this.workflow()),
  );
  readonly countLine = computed(() => nodeCountLine(this.workflow()?.nodes));
  readonly inputs = computed(() =>
    Object.entries(this.workflow()?.inputs ?? {}).map(([name, what]) => ({
      name,
      what: String(what ?? ""),
    })),
  );

  limitTokens(): string {
    const n = this.agent()?.limits?.max_tokens;
    return n ? compact(n) : "hub default";
  }
  wallClock(): string {
    const s = this.agent()?.limits?.wall_clock_s;
    return s ? spanLabel(s) : "hub default";
  }
  budget(): string {
    const b = this.agent()?.budget;
    if (!b?.daily_tokens) return "none set";
    return `${compact(b.daily_tokens)} tokens${b.hard_stop === false ? " (soft)" : ", hard stop"}`;
  }
}
