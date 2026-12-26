import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  Input,
  Output,
  computed,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";

import {
  DefinitionSummary,
  RegistryCatalog,
  RegistryKind,
} from "../shared/agent-hub-api.service";
import { IconComponent } from "../shared/ui/icon.component";
import {
  CardActivity,
  ChipMeta,
  DEFINITION_STATUS_META,
  MODE_META,
  StatusFilter,
  activityMeta,
  ago,
  hasWaitingDraft,
  isUnattended,
  matchesFilter,
  nodeCountLine,
  nodeMeta,
  toolsByTier,
  triggerMeta,
} from "./agents.model";
import { AgChipComponent } from "./chip.component";

interface Card {
  d: DefinitionSummary;
  status: ChipMeta;
  mode: ChipMeta | null;
  triggers: ChipMeta[];
  unattended: boolean;
  waitingDraft: boolean;
  /** "12 tools · 2 write" or "5 steps · 1 gate" */
  facts: string;
  writes: boolean;
  nodes: { id: string; meta: ChipMeta }[];
  activity: CardActivity | null;
  last: { meta: ChipMeta; when: string } | null;
}

/**
 * The registry list: search, a status filter with counts, and one card per
 * agent or workflow that shows its state without a click (status, mode, what
 * starts it, what it may touch, how its last runs ended, a draft that waits).
 * Pure view: the parent owns the data and the selection.
 */
@Component({
  selector: "app-definition-list",
  standalone: true,
  imports: [FormsModule, IconComponent, AgChipComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="tools">
      <label class="search">
        <pp-icon name="search" [size]="14" />
        <input
          type="search"
          [ngModel]="query()"
          (ngModelChange)="query.set($event)"
          [placeholder]="
            kind === 'agent'
              ? 'Search name, role, tool, trigger'
              : 'Search name, step, trigger'
          "
          [attr.aria-label]="'Search ' + kind + 's'"
        />
      </label>
      <div class="seg" role="group" aria-label="Filter by status">
        @for (f of filters(); track f.key) {
          <button
            type="button"
            class="seg__b"
            [class.on]="status() === f.key"
            [disabled]="!f.n && f.key !== 'all'"
            (click)="status.set(f.key)"
          >
            {{ f.label }} <span class="seg__n">{{ f.n }}</span>
          </button>
        }
      </div>
    </div>

    @if (loading) {
      <p class="empty">Loading the registry…</p>
    } @else if (!items.length) {
      <div class="empty">
        <pp-icon [name]="kind === 'agent' ? 'bot' : 'branch'" [size]="22" />
        <strong>No {{ kind }}s yet.</strong>
        @if (kind === "agent") {
          <span
            >The builtin agents are seeded when agent-hub first starts. Create
            your own with "+ New agent": it starts as a draft and cannot run
            until you publish it.</span
          >
        } @else {
          <span
            >A workflow chains agent tasks, human gates and platform runs.
            Create one with "+ New workflow": it starts as a draft and cannot
            run until you publish it.</span
          >
        }
      </div>
    } @else if (!cards().length) {
      <div class="empty">
        <strong>Nothing matches.</strong>
        <span>No {{ kind }} fits this search and filter.</span>
        <button type="button" class="link" (click)="clear()">
          Clear the filter
        </button>
      </div>
    } @else {
      @for (c of cards(); track c.d.name) {
        <button
          type="button"
          class="card"
          [class.selected]="c.d.name === selected"
          [class.card--retired]="c.d.status === 'retired'"
          [class.card--draft]="c.waitingDraft || c.d.status === 'draft'"
          [attr.aria-pressed]="c.d.name === selected"
          (click)="pick.emit(c.d.name)"
        >
          <span
            class="tile"
            [class]="'tile tile--' + (c.mode?.tone ?? 'brand')"
          >
            <pp-icon
              [name]="c.mode?.icon ?? (kind === 'agent' ? 'bot' : 'branch')"
              [size]="18"
            />
          </span>
          <span class="body">
            <span class="row">
              <span class="name">{{ c.d.name }}</span>
              <app-ag-chip
                [tone]="c.status.tone"
                [icon]="c.status.icon"
                [hint]="c.status.hint"
                >{{ c.status.label }}</app-ag-chip
              >
            </span>
            @if (c.d.role) {
              <span class="role">{{ c.d.role }}</span>
            }
            <span class="chips">
              @if (c.mode; as m) {
                <app-ag-chip [tone]="m.tone" [icon]="m.icon" [hint]="m.hint">{{
                  m.label
                }}</app-ag-chip>
              }
              @for (t of c.triggers; track $index) {
                <app-ag-chip [tone]="t.tone" [icon]="t.icon" [hint]="t.hint">{{
                  t.label
                }}</app-ag-chip>
              }
              @if (c.d.builtin) {
                <app-ag-chip
                  tone="neutral"
                  icon="lock"
                  hint="Seeded with the platform. It cannot be retired; publish a new version to change it."
                  >builtin</app-ag-chip
                >
              }
            </span>
            @if (c.nodes.length) {
              <span class="flow" [attr.title]="c.facts">
                @for (n of c.nodes; track n.id; let last = $last) {
                  <span
                    class="flow__n"
                    [class]="'flow__n tone-' + n.meta.tone"
                    [attr.title]="n.id + ': ' + n.meta.label"
                  >
                    <pp-icon [name]="n.meta.icon" [size]="12" />
                  </span>
                  @if (!last) {
                    <span class="flow__l"></span>
                  }
                }
              </span>
            }
            <span class="meta">
              <span class="meta__run">
                @if (c.activity; as a) {
                  <span class="dots" aria-hidden="true">
                    @for (r of a.recent; track $index) {
                      <span
                        class="dot"
                        [class]="'dot tone-' + tone(r.status)"
                        [attr.title]="r.status"
                      ></span>
                    }
                  </span>
                }
                @if (c.last; as l) {
                  <span [class]="'last tone-' + l.meta.tone">{{
                    l.meta.label
                  }}</span>
                  <span>{{ l.when }}</span>
                } @else if (activityKnown) {
                  <span>{{
                    kind === "agent" ? "never woken" : "never run"
                  }}</span>
                }
              </span>
              <span class="meta__facts" [class.meta__facts--warn]="c.writes">
                v{{ c.d.active_version ?? c.d.latest_version ?? "?" }}
                @if (c.facts) {
                  · {{ c.facts }}
                }
              </span>
            </span>
            @if (c.waitingDraft) {
              <span class="note">
                <pp-icon name="pencil" [size]="12" />
                Draft v{{ c.d.latest_version }} is not published. v{{
                  c.d.active_version
                }}
                is what runs.
              </span>
            } @else if (c.d.status === "draft") {
              <span class="note">
                <pp-icon name="pencil" [size]="12" />
                Not published yet, so it cannot run.
              </span>
            }
          </span>
        </button>
      }
    }
  `,
  styles: [
    `
      :host {
        display: flex;
        flex-direction: column;
        gap: 8px;
        min-width: 0;
      }
      .tools {
        display: flex;
        flex-direction: column;
        gap: 6px;
      }
      .search {
        display: flex;
        align-items: center;
        gap: 6px;
        padding: 0 10px;
        border: 1px solid var(--border);
        border-radius: var(--radius-md, 8px);
        background: var(--bg-surface);
        color: var(--text-muted);
      }
      .search:focus-within {
        border-color: var(--brand);
        box-shadow: var(--focus-ring, 0 0 0 3px rgba(83, 51, 237, 0.2));
      }
      .search input:focus,
      .search input:focus-visible {
        outline: none;
        box-shadow: none;
      }
      .search input {
        flex: 1;
        min-width: 0;
        border: 0;
        outline: 0;
        background: transparent;
        color: var(--text-primary);
        font: inherit;
        font-size: 13px;
        padding: 7px 0;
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
        padding: 3px 10px;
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
      .seg__b:disabled {
        opacity: 0.45;
        cursor: default;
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
        padding: 14px;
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
      .card {
        display: flex;
        gap: 10px;
        align-items: flex-start;
        width: 100%;
        text-align: left;
        border: 1px solid var(--border);
        border-left: 3px solid transparent;
        border-radius: var(--radius-lg, 10px);
        padding: 10px 12px 10px 10px;
        background: var(--bg-surface);
        color: var(--text-primary);
        font: inherit;
        cursor: pointer;
        transition:
          border-color 0.14s ease,
          box-shadow 0.14s ease;
      }
      .card:hover {
        border-color: color-mix(in srgb, var(--brand) 45%, var(--border));
        box-shadow: var(--shadow-sm);
      }
      .card:focus-visible {
        outline: none;
        box-shadow: var(--focus-ring, 0 0 0 3px rgba(83, 51, 237, 0.3));
      }
      .card.selected {
        border-color: var(--brand);
        box-shadow: 0 0 0 1px var(--brand) inset;
      }
      .card--draft {
        border-left-color: var(--color-warning);
      }
      .card--retired {
        opacity: 0.6;
      }
      .tile {
        flex: none;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 34px;
        height: 34px;
        border-radius: 9px;
      }
      .tile--brand {
        background: color-mix(in srgb, var(--brand) 14%, transparent);
        color: var(--brand);
      }
      .tile--info {
        background: color-mix(in srgb, var(--color-info) 16%, transparent);
        color: var(--color-info);
      }
      .tile--danger {
        background: color-mix(in srgb, var(--color-danger) 16%, transparent);
        color: var(--color-danger);
      }
      .body {
        flex: 1;
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: 5px;
      }
      .row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
      }
      .name {
        font-family: var(--font-mono, ui-monospace, monospace);
        font-weight: 600;
        font-size: 13.5px;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .role {
        font-size: 12.5px;
        color: var(--text-secondary);
        line-height: 1.35;
        display: -webkit-box;
        -webkit-line-clamp: 2;
        -webkit-box-orient: vertical;
        overflow: hidden;
      }
      .chips {
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
      }
      .flow {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        row-gap: 3px;
      }
      .flow__n {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 20px;
        height: 20px;
        border-radius: 6px;
        background: var(--bg-muted);
      }
      .flow__l {
        width: 8px;
        height: 1px;
        background: var(--border-strong, var(--border));
      }
      .meta {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        align-items: center;
        gap: 3px 8px;
        font-size: 11.5px;
        color: var(--text-muted);
      }
      .meta__run {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        min-width: 0;
      }
      .meta__facts {
        white-space: nowrap;
      }
      .meta__run > span {
        white-space: nowrap;
      }
      .last {
        font-weight: 600;
      }
      .dots {
        display: inline-flex;
        gap: 3px;
        flex-direction: row-reverse;
      }
      .dot {
        width: 7px;
        height: 7px;
        border-radius: 50%;
        background: currentColor;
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
        color: var(--text-muted);
      }
      .note {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        font-size: 11.5px;
        color: var(--color-warning);
      }
    `,
  ],
})
export class DefinitionListComponent {
  @Input({ required: true }) kind: RegistryKind = "agent";
  @Input() selected: string | null = null;
  @Input() loading = false;
  /** False until the first activity poll answered: say nothing instead of "never". */
  @Input() activityKnown = false;

  @Input() set items(v: DefinitionSummary[]) {
    this.items$.set(v ?? []);
  }
  get items(): DefinitionSummary[] {
    return this.items$();
  }
  @Input() set activity(v: Map<string, CardActivity>) {
    this.activity$.set(v ?? new Map());
  }
  @Input() set catalog(v: RegistryCatalog | null) {
    this.catalog$.set(v);
  }
  /** Changes on every poll so "4 min ago" stays true without a reload. */
  @Input() set now(v: number) {
    this.now$.set(v);
  }

  @Output() readonly pick = new EventEmitter<string>();

  readonly query = signal("");
  readonly status = signal<StatusFilter>("all");

  private readonly items$ = signal<DefinitionSummary[]>([]);
  private readonly activity$ = signal<Map<string, CardActivity>>(new Map());
  private readonly catalog$ = signal<RegistryCatalog | null>(null);
  private readonly now$ = signal(Date.now());

  readonly filters = computed(() => {
    const all = this.items$();
    const n = (s: string) => all.filter((d) => d.status === s).length;
    return [
      { key: "all" as StatusFilter, label: "All", n: all.length },
      { key: "active" as StatusFilter, label: "Active", n: n("active") },
      { key: "draft" as StatusFilter, label: "Draft", n: n("draft") },
      { key: "retired" as StatusFilter, label: "Retired", n: n("retired") },
    ];
  });

  readonly cards = computed<Card[]>(() => {
    const now = this.now$();
    const catalog = this.catalog$();
    const activity = this.activity$();
    return this.items$()
      .filter((d) => matchesFilter(d, this.query(), this.status()))
      .map((d) => {
        const a = activity.get(d.name) ?? null;
        const newest = a?.recent[0] ?? null;
        const tiers = toolsByTier(d.tools, catalog);
        const writes = tiers.write.length + tiers.execute.length;
        const facts =
          d.kind === "agent"
            ? d.tools
              ? `${d.tools.length} tool${d.tools.length === 1 ? "" : "s"}` +
                (writes ? ` · ${writes} can write` : "")
              : ""
            : nodeCountLine(d.nodes);
        return {
          d,
          status: DEFINITION_STATUS_META[d.status],
          mode: d.mode ? MODE_META[d.mode] : null,
          triggers: (d.triggers ?? [])
            .filter((t) => t.kind !== "manual")
            .map(triggerMeta),
          unattended: isUnattended(d.triggers),
          waitingDraft: hasWaitingDraft(d),
          facts,
          writes: d.kind === "agent" && writes > 0,
          nodes: (d.nodes ?? []).map((n) => ({
            id: n.id,
            meta: nodeMeta(n.type),
          })),
          activity: a,
          last: newest
            ? { meta: activityMeta(newest.status), when: ago(newest.at, now) }
            : null,
        };
      });
  });

  tone(status: string): string {
    return activityMeta(status).tone;
  }

  clear(): void {
    this.query.set("");
    this.status.set("all");
  }
}
