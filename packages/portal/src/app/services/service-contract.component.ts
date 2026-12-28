import {
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
  untracked,
} from "@angular/core";
import { FormsModule } from "@angular/forms";

import { UiService } from "../shared/ui.service";
import { BadgeComponent } from "../shared/ui/badge.component";
import { ButtonComponent } from "../shared/ui/button.component";
import { IconComponent } from "../shared/ui/icon.component";
import {
  AddedRequests,
  ContractOperation,
  ContractView,
  STATE_FILTERS,
  StateFilter,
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
  stateIcon,
  stateLabel,
  stateTone,
  uploadProblem,
  uploadSentence,
} from "./contract.models";
import { ContractsService } from "./contracts.service";
import { describeError } from "./service-form.component";
import { ago } from "./service.models";
import { SERVICES_STYLES } from "./services.styles";

/**
 * The contract of one connection (ADR-0022 phase 4): upload an OpenAPI 3
 * file, see which operations a request or a step already calls, and add the
 * rest to the collection. Adding writes the named action the connection
 * lacks and creates the request; the registry does both.
 */
@Component({
  selector: "app-service-contract",
  standalone: true,
  imports: [FormsModule, BadgeComponent, ButtonComponent, IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <input
      #file
      type="file"
      hidden
      accept=".json,.yaml,.yml,application/json,application/yaml"
      aria-label="OpenAPI 3 file"
      (change)="picked(file)"
    />

    @if (refused(); as r) {
      <div class="problems refused" role="alert">
        <pp-icon name="alert-circle" [size]="14" />
        <span>{{ r }}</span>
        <button class="iconbtn" title="Dismiss" (click)="refused.set('')">
          <pp-icon name="x" [size]="13" />
        </button>
      </div>
    }
    @if (loading()) {
      <p class="muted">Loading…</p>
    } @else if (error()) {
      <p class="empty">
        {{ error() }}
        <button class="linkbtn" (click)="load()">Try again</button>
      </p>
    } @else if (!contract()) {
      <!-- no contract yet -->
      <div class="empty up">
        <p>
          <strong>No contract for {{ connection() }}.</strong> Upload the
          OpenAPI 3 file of this API (JSON or YAML, 2 MB at most). PayProbe
          reads its operations and offers each one as a request. The file is
          read here and now: nothing is fetched from a URL, and only the
          operations are kept.
        </p>
        <pp-button
          variant="primary"
          size="sm"
          icon="plus"
          [disabled]="busy()"
          (click)="file.click()"
          >{{ busy() ? "Reading…" : "Upload a contract" }}</pp-button
        >
      </div>
    } @else {
      @if (contract(); as c) {
        <!-- the facts of the upload -->
        <div class="head">
          <div class="head__main">
            <div class="head__title">
              <pp-icon name="book" [size]="16" />
              <strong>{{ name(c) }}</strong>
              <span class="chip" title="The version of the specification"
                >OpenAPI {{ c.openapi }}</span
              >
            </div>
            <div class="head__facts muted">
              @if (c.file_name) {
                <span>{{ c.file_name }}</span>
              }
              <span>{{ size(c.size) }}</span>
              <span [title]="c.uploaded_at"
                >uploaded {{ ago(c.uploaded_at) || c.uploaded_at }}</span
              >
              @if (c.uploaded_by) {
                <span>by {{ c.uploaded_by }}</span>
              }
              <span [title]="'SHA-256 of the uploaded file: ' + c.sha256"
                >hash {{ c.sha256.slice(0, 8) }}</span
              >
            </div>
          </div>
          <pp-button
            variant="secondary"
            size="sm"
            icon="rotate-cw"
            title="Upload a newer file. Requests and actions already added stay."
            [disabled]="busy()"
            (click)="file.click()"
            >Replace</pp-button
          >
          <button
            class="iconbtn"
            title="Delete the contract. Requests and actions already added stay."
            [disabled]="busy()"
            (click)="remove()"
          >
            <pp-icon name="x" [size]="16" />
          </button>
        </div>

        <!-- how much of it is called -->
        <div class="meter" [title]="meterHint(c)">
          <div class="meter__bar">
            <span
              class="meter__fill"
              [class]="'meter__fill--' + tone(c)"
              [style.width.%]="percent(c)"
            ></span>
          </div>
          <span class="meter__text">
            <strong>{{ text(c) }}</strong>
            <span class="muted">· {{ c.with_request }} by a request</span>
          </span>
        </div>

        @if (c.server_paths.length) {
          <p class="note" [class.note--warn]="pathMissing()">
            <pp-icon
              [name]="pathMissing() ? 'alert-circle' : 'info'"
              [size]="14"
            />
            <span>
              The contract's paths start under
              @for (p of c.server_paths; track p; let last = $last) {
                <code>{{ p }}</code
                >{{ last ? "." : " or " }}
              }
              @if (address()) {
                This connection sends to <code>{{ address() }}</code
                >.
              }
              @if (pathMissing()) {
                The base URL does not end with that path: add it to the
                connection, or every request misses it.
              }
            </span>
          </p>
        }

        @if (c.lost_actions?.length) {
          <div class="problems lost" role="alert">
            <strong>{{ lostText(c) }}</strong>
            A run or Send sends such a step to the base URL, not to its
            operation. It happens when the connection is saved from an editor
            that was opened before the actions were added.
            <ul>
              @for (l of c.lost_actions ?? []; track l.name) {
                <li>
                  <code>{{ l.name }}</code> would be sent as
                  <code>{{ l.sends }}</code>
                  @for (r of l.requests; track r.id) {
                    <button class="linkbtn" (click)="openRequest.emit(r.id)">
                      {{ r.name }}
                    </button>
                  }
                  @if (!l.operation) {
                    <span class="muted"
                      >· no operation of this contract writes it</span
                    >
                  }
                </li>
              }
            </ul>
            @if (repairs(c).length) {
              <pp-button
                variant="secondary"
                size="sm"
                icon="rotate-cw"
                [disabled]="busy()"
                (click)="repair(c)"
                >Write the actions again</pp-button
              >
            }
          </div>
        }
        @if (notice(); as n) {
          <p class="note note--ok" role="status">
            <pp-icon name="check" [size]="14" />
            <span>{{ n }}</span>
            <button class="iconbtn" title="Dismiss" (click)="notice.set('')">
              <pp-icon name="x" [size]="13" />
            </button>
          </p>
        }
        @if (problems().length) {
          <div class="problems" role="alert">
            {{ problemsTitle() }}
            <ul>
              @for (p of problems(); track p.operation) {
                <li>
                  <code>{{ p.operation }}</code> {{ p.reason }}
                </li>
              }
            </ul>
          </div>
        }

        <!-- the operations -->
        <div class="bar">
          <input
            class="inline-input bar__q"
            type="text"
            placeholder="Filter by path, method, summary or tag…"
            aria-label="Filter operations"
            [ngModel]="query()"
            (ngModelChange)="query.set($event)"
          />
          <select
            class="inline-input"
            aria-label="Show"
            [ngModel]="state()"
            (ngModelChange)="state.set($event)"
          >
            @for (f of filters; track f.value) {
              <option [value]="f.value">{{ f.label }}</option>
            }
          </select>
          <span class="muted bar__n"
            >{{ shown().length }} of {{ c.operations.length }}</span
          >
          <span class="spacer"></span>
          <pp-button
            variant="primary"
            size="sm"
            icon="plus"
            [disabled]="busy() || !open().length"
            [title]="
              open().length
                ? 'Add a request for every operation shown that has none'
                : 'Every operation shown has a request, or cannot have one'
            "
            (click)="addShown()"
            >{{ busy() ? progress() || "Adding…" : addLabel() }}</pp-button
          >
        </div>

        @for (g of groups(); track g.tag) {
          <div class="tag">
            <button
              class="tag__head"
              [attr.aria-expanded]="!closed().has(g.tag)"
              (click)="toggle(g.tag)"
            >
              <pp-icon
                [name]="closed().has(g.tag) ? 'chevron-right' : 'chevron'"
                [size]="13"
              />
              <strong>{{ g.tag || "No tag" }}</strong>
              <span class="muted"
                >{{ g.covered }} of {{ g.operations.length }} called</span
              >
            </button>
            @if (!closed().has(g.tag)) {
              @for (o of g.operations; track o.id) {
                <div class="op" [class.op--off]="!o.offered">
                  <pp-badge [tone]="methodTone(o.method)">{{
                    o.method
                  }}</pp-badge>
                  <div class="op__main">
                    <div class="op__line">
                      <code class="op__path">{{ o.path }}</code>
                      @if (o.deprecated) {
                        <span
                          class="chip chip--off"
                          title="The contract marks it deprecated"
                          >deprecated</span
                        >
                      }
                    </div>
                    <div class="op__sub muted">
                      @if (o.summary) {
                        <span>{{ o.summary }}</span>
                      }
                      @if (shape(o); as s) {
                        <span>{{ s }}</span>
                      }
                      @if (o.action) {
                        <span title="The connection's action that sends it"
                          >action <code>{{ o.action }}</code></span
                        >
                      }
                    </div>
                    @if (o.issue) {
                      <div class="op__issue">
                        <pp-icon name="alert-circle" [size]="12" />
                        {{ o.issue }}
                      </div>
                    }
                  </div>
                  @if (o.requests.length) {
                    <button
                      class="chip chip--ok"
                      [title]="stateHint(o) + '. Open it.'"
                      (click)="openRequest.emit(o.requests[0].id)"
                    >
                      <pp-icon [name]="stateIcon(o)" [size]="12" />
                      {{
                        o.requests.length > 1
                          ? o.requests.length + " requests"
                          : "Request"
                      }}
                    </button>
                  } @else {
                    <span
                      class="chip"
                      [class.chip--warn]="stateTone(o) === 'warning'"
                      [class.chip--info]="stateTone(o) === 'info'"
                      [class.chip--off]="!o.offered"
                      [title]="stateHint(o)"
                    >
                      <pp-icon [name]="stateIcon(o)" [size]="12" />
                      {{ stateLabel(o) }}
                    </span>
                  }
                  @if (addable(o)) {
                    <button
                      class="linkbtn op__add"
                      [disabled]="busy()"
                      [title]="
                        'Add a request for ' + o.id + ' to ' + connection()
                      "
                      (click)="addOne(o)"
                    >
                      <pp-icon name="plus" [size]="12" /> Add
                    </button>
                  } @else {
                    <span class="op__add"></span>
                  }
                </div>
              }
            }
          </div>
        } @empty {
          <p class="muted pad">
            No operation matches.
            <button class="linkbtn" (click)="clearFilter()">Clear</button>
          </p>
        }

        @if (c.unmatched_actions.length) {
          <div class="sec">
            <div class="sec__head">
              <pp-icon name="help" [size]="15" /> Actions that are not in the
              contract
              <span class="sec__n">{{ c.unmatched_actions.length }}</span>
            </div>
            <p class="muted small">
              The connection names these actions and the contract describes no
              operation with their method and path. They are still sent as
              written.
            </p>
            @for (a of c.unmatched_actions; track a.name) {
              <div class="op">
                <code>{{ a.name }}</code>
                <div class="op__main">
                  <code class="op__path">{{ a.label }}</code>
                </div>
                <span class="chip chip--off"
                  >{{ a.steps }} {{ a.steps === 1 ? "step" : "steps" }}</span
                >
              </div>
            }
          </div>
        }
      }
    }
  `,
  styles: [
    SERVICES_STYLES,
    `
      .small {
        font-size: 0.78rem;
        margin: 0 0 0.5rem;
      }
      .pad {
        padding: 0.6rem 0;
      }
      .up p {
        margin: 0 0 0.7rem;
      }
      .head {
        display: flex;
        align-items: flex-start;
        gap: 8px;
        margin-bottom: 0.7rem;
      }
      .head__main {
        flex: 1 1 0;
        min-width: 0;
      }
      .head__title {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
        font-size: 0.95rem;
      }
      .head__facts {
        display: flex;
        flex-wrap: wrap;
        gap: 2px 12px;
        margin-top: 3px;
        font-size: 0.75rem;
      }
      .meter {
        display: flex;
        align-items: center;
        gap: 10px;
        margin-bottom: 0.7rem;
        font-size: 0.82rem;
      }
      .meter__bar {
        flex: 0 1 220px;
        min-width: 80px;
        height: 8px;
        border-radius: 999px;
        background: var(--color-bg-soft);
        box-shadow: inset 0 0 0 1px var(--color-border);
        overflow: hidden;
      }
      .meter__fill {
        display: block;
        height: 100%;
        border-radius: 999px;
        background: var(--color-muted);
      }
      .meter__fill--success {
        background: var(--color-success, #3c9a5f);
      }
      .meter__fill--warning {
        background: var(--color-warning, #c78a2d);
      }
      .meter__fill--danger {
        background: var(--color-danger, #c0504d);
      }
      .meter__text {
        display: flex;
        flex-wrap: wrap;
        gap: 2px 6px;
      }
      .note {
        display: flex;
        align-items: flex-start;
        gap: 7px;
        margin: 0 0 0.7rem;
        padding: 0.45rem 0.65rem;
        border: 1px solid var(--color-border);
        border-radius: 8px;
        font-size: 0.78rem;
        line-height: 1.5;
      }
      .note > span {
        flex: 1 1 0;
        min-width: 0;
      }
      .note pp-icon {
        flex: none;
        margin-top: 2px;
      }
      .note--warn {
        border-color: var(--color-warning, #c78a2d);
        color: var(--color-warning, #c78a2d);
      }
      .note--ok {
        border-color: var(--color-success, #3c9a5f);
      }
      .note--ok .iconbtn {
        padding: 0;
      }
      .refused {
        display: flex;
        align-items: flex-start;
        gap: 7px;
        margin-bottom: 0.7rem;
      }
      .refused > span {
        flex: 1 1 0;
        min-width: 0;
      }
      .refused pp-icon {
        flex: none;
        margin-top: 2px;
      }
      .refused .iconbtn {
        padding: 0;
      }
      .lost {
        margin-bottom: 0.7rem;
      }
      .lost .linkbtn {
        margin-left: 6px;
      }
      .lost pp-button {
        display: inline-block;
        margin-top: 0.5rem;
      }
      .problems ul {
        margin: 0.3rem 0 0;
        padding-left: 1rem;
      }
      .bar {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
        margin-bottom: 0.6rem;
      }
      .bar__q {
        flex: 1 1 200px;
        min-width: 0;
      }
      .bar__n {
        font-size: 0.75rem;
        white-space: nowrap;
      }
      .tag {
        border: 1px solid var(--color-border);
        border-radius: 10px;
        margin-bottom: 0.55rem;
        overflow: hidden;
      }
      .tag__head {
        display: flex;
        align-items: center;
        gap: 8px;
        width: 100%;
        padding: 0.4rem 0.7rem;
        border: none;
        background: var(--color-bg-soft);
        color: inherit;
        font: inherit;
        font-size: 0.8rem;
        text-align: left;
        cursor: pointer;
      }
      .tag__head .muted {
        font-size: 0.74rem;
      }
      .op {
        display: flex;
        align-items: flex-start;
        gap: 9px;
        padding: 0.45rem 0.7rem;
        border-top: 1px solid var(--color-border);
        font-size: 0.82rem;
      }
      .sec .op:first-of-type {
        border-top: none;
      }
      .sec .op > code {
        min-width: 9em;
      }
      .op--off {
        opacity: 0.75;
      }
      .op > pp-badge,
      .op > .chip,
      .op > code {
        flex: none;
        margin-top: 1px;
        white-space: nowrap;
      }
      .op > pp-badge {
        display: inline-block;
        width: 5.8em;
      }
      .op__main {
        flex: 1 1 0;
        min-width: 0;
      }
      .op__line {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 2px 8px;
      }
      .op__path {
        overflow-wrap: anywhere;
        font-weight: 600;
      }
      .op__sub {
        display: flex;
        flex-wrap: wrap;
        gap: 1px 12px;
        margin-top: 2px;
        font-size: 0.76rem;
      }
      .op__issue {
        display: flex;
        align-items: flex-start;
        gap: 5px;
        margin-top: 3px;
        font-size: 0.75rem;
        color: var(--color-warning, #c78a2d);
      }
      .op__issue pp-icon {
        flex: none;
        margin-top: 2px;
      }
      .op__add {
        flex: none;
        width: 3.2em;
        display: inline-flex;
        align-items: center;
        gap: 3px;
        margin-top: 2px;
        white-space: nowrap;
        text-decoration: none;
        font-size: 0.78rem;
      }
      .op__add:disabled {
        opacity: 0.5;
        cursor: default;
      }
      .chip--ok {
        border-color: var(--color-success, #3c9a5f);
        color: var(--color-success, #3c9a5f);
      }
      .chip--info {
        border-color: var(--color-info, #4a6fa5);
        color: var(--color-info, #4a6fa5);
      }
    `,
  ],
})
export class ServiceContractComponent {
  private readonly api = inject(ContractsService);
  private readonly ui = inject(UiService);

  /** The connection whose contract this is. */
  readonly connection = input.required<string>();
  /** Where the connection sends, for the server-path note. */
  readonly address = input("");
  /** True when the registry says the connection has a contract. With false
   *  nothing is read: the panel offers the upload. */
  readonly present = input(false);

  /** The collection changed: requests were created, or the contract was
   *  uploaded or deleted. The page reads the service again. */
  readonly changed = output<void>();
  /** A request chip was clicked: its scenario id. */
  readonly openRequest = output<string>();

  readonly contract = signal<ContractView | null>(null);
  readonly loading = signal(false);
  readonly error = signal("");
  readonly busy = signal(false);
  readonly progress = signal("");
  /** What the last upload or add did. */
  readonly notice = signal("");
  readonly problems = signal<{ operation: string; reason: string }[]>([]);
  readonly problemsTitle = signal("");
  /** Why the last file was not taken. It stays until the next file. */
  readonly refused = signal("");
  /** The connection the panel last showed, to tell a new one from a contract
   *  that appeared or went on the same one. */
  private shownFor = "";
  readonly query = signal("");
  readonly state = signal<StateFilter>("all");
  /** Tags whose operations are folded. */
  readonly closed = signal<ReadonlySet<string>>(new Set());

  readonly filters = STATE_FILTERS;
  readonly size = size;
  readonly ago = ago;
  readonly name = contractName;
  readonly methodTone = methodTone;
  readonly stateLabel = stateLabel;
  readonly stateTone = stateTone;
  readonly stateIcon = stateIcon;
  readonly stateHint = stateHint;
  readonly shape = shapeText;
  readonly addable = addable;

  readonly shown = computed(() =>
    filterOperations(
      this.contract()?.operations ?? [],
      this.query(),
      this.state(),
    ),
  );
  readonly groups = computed(() => operationGroups(this.shown()));
  /** The operations shown that "Add" makes a request for. */
  readonly open = computed(() => this.shown().filter(addable));
  readonly filtered = computed(
    () => !!this.query().trim() || this.state() !== "all",
  );
  readonly addLabel = computed(() => {
    const n = this.open().length;
    if (!n) return "Nothing to add";
    return this.filtered() ? `Add the ${n} shown` : `Add all ${n}`;
  });
  readonly pathMissing = computed(() =>
    serverPathMissing(this.address(), this.contract()?.server_paths ?? []),
  );

  constructor() {
    // another connection, or a contract that appeared or went: read again
    effect(() => {
      const name = this.connection();
      const present = this.present();
      untracked(() => {
        if (name !== this.shownFor) {
          // another connection: nothing of the last one stays
          this.shownFor = name;
          this.contract.set(null);
          this.notice.set("");
          this.refused.set("");
          this.problems.set([]);
          this.query.set("");
          this.state.set("all");
          this.closed.set(new Set());
        }
        if (present) this.load();
        else {
          this.contract.set(null);
          this.error.set("");
        }
      });
    });
  }

  text(c: ContractView): string {
    return coverageText(c.covered, c.operation_count);
  }
  percent(c: ContractView): number {
    return coveragePercent(c.covered, c.operation_count);
  }
  tone(c: ContractView): string {
    return coverageTone(c.covered, c.operation_count);
  }
  meterHint(c: ContractView): string {
    return (
      `${c.covered} of ${c.operation_count} operations are called by a request ` +
      `or by a step of a scenario that reaches ${c.connection}. ` +
      `${c.with_request} have a request of their own.`
    );
  }

  load(): void {
    const name = this.connection();
    this.loading.set(!this.contract());
    this.api.get(name).subscribe({
      next: (c) => {
        if (this.connection() !== name) return;
        this.contract.set(c);
        this.error.set("");
        this.loading.set(false);
      },
      error: (e) => {
        if (this.connection() !== name) return;
        this.loading.set(false);
        this.contract.set(null);
        this.error.set(
          e?.status === 404
            ? ""
            : describeError(e, "The contract could not be read."),
        );
      },
    });
  }

  toggle(tag: string): void {
    this.closed.update((s) => {
      const next = new Set(s);
      if (next.has(tag)) next.delete(tag);
      else next.add(tag);
      return next;
    });
  }

  clearFilter(): void {
    this.query.set("");
    this.state.set("all");
  }

  /** A file was picked: check it, read it and send its text. */
  async picked(el: HTMLInputElement): Promise<void> {
    const file = el.files?.[0];
    el.value = ""; // the same file can be picked again
    if (!file) return;
    const problem = uploadProblem(file);
    if (problem) {
      this.refused.set(problem);
      return;
    }
    const name = this.connection();
    this.busy.set(true);
    this.refused.set("");
    this.problems.set([]);
    try {
      const text = await file.text();
      this.api.upload(name, text, file.name).subscribe({
        next: (u) => {
          this.busy.set(false);
          if (this.connection() !== name) return;
          this.contract.set(u);
          this.error.set("");
          this.notice.set(uploadSentence(u));
          this.changed.emit();
        },
        error: (e) => {
          this.busy.set(false);
          if (this.connection() !== name) return;
          this.refused.set(
            e?.status === 404
              ? "This registry is older than contracts (ADR-0022 phase 4). Update scenario-service."
              : describeError(e, "The contract was not read."),
          );
        },
      });
    } catch {
      this.busy.set(false);
      this.refused.set("The file could not be read.");
    }
  }

  async remove(): Promise<void> {
    const c = this.contract();
    if (!c) return;
    const ok = await this.ui.confirm(
      `Delete the contract of ${c.connection}? The requests and the actions ` +
        "added from it stay. Only the list of operations and the coverage go.",
      { title: "Delete the contract", confirmLabel: "Delete", danger: true },
    );
    if (!ok) return;
    this.busy.set(true);
    this.api.remove(c.connection).subscribe({
      next: () => {
        this.busy.set(false);
        this.contract.set(null);
        this.notice.set("");
        this.problems.set([]);
        this.ui.toast("success", "Contract deleted.");
        this.changed.emit();
      },
      error: (e) => {
        this.busy.set(false);
        this.ui.toast(
          "error",
          describeError(e, "The contract was not deleted."),
        );
      },
    });
  }

  addOne(o: ContractOperation): void {
    this.add([o.id]);
  }

  lostText(c: ContractView): string {
    return lostSentence(c.lost_actions ?? []);
  }
  repairs(c: ContractView): string[] {
    return lostRepairs(c.lost_actions ?? []);
  }
  /** Write the lost actions again. The requests exist, so none is created. */
  repair(c: ContractView): void {
    this.add(this.repairs(c));
  }

  async addShown(): Promise<void> {
    const ids = this.open().map((o) => o.id);
    if (!ids.length) return;
    if (ids.length > 1) {
      const ok = await this.ui.confirm(
        `Add ${ids.length} requests to ${this.connection()}? Each one is saved ` +
          "as a scenario of one step, and the actions the connection lacks are " +
          "written on it.",
        { title: "Add requests", confirmLabel: `Add ${ids.length}` },
      );
      if (!ok) return;
    }
    this.add(ids);
  }

  /** Add operations in calls of 200, so a large contract shows progress. */
  private add(ids: string[]): void {
    const name = this.connection();
    const total = ids.length;
    const sum: AddedRequests = {
      actions_added: [],
      requests_created: [],
      existing: 0,
      skipped: [],
      failed: [],
      remaining: 0,
    };
    this.busy.set(true);
    this.notice.set("");
    this.problems.set([]);
    const step = (from: number): void => {
      const batch = ids.slice(from, from + 200);
      if (!batch.length) return done();
      if (total > 200) this.progress.set(`Adding ${from} of ${total}…`);
      this.api.add(name, { operations: batch }).subscribe({
        next: (a) => {
          sum.actions_added.push(...a.actions_added);
          sum.requests_created.push(...a.requests_created);
          sum.existing += a.existing;
          sum.skipped.push(...a.skipped);
          sum.failed.push(...a.failed);
          step(from + 200);
        },
        error: (e) => {
          this.ui.toast(
            "error",
            e?.status === 404
              ? "The contract or the connection is gone. Read the page again."
              : describeError(e, "The requests were not added."),
          );
          done();
        },
      });
    };
    const done = (): void => {
      this.busy.set(false);
      this.progress.set("");
      if (sum.requests_created.length || sum.existing || sum.skipped.length)
        this.notice.set(addedSentence(sum));
      const bad = [...sum.failed, ...sum.skipped];
      this.problemsTitle.set(
        sum.failed.length
          ? "Not every request was saved:"
          : "Not offered as a request:",
      );
      this.problems.set(bad.slice(0, 20));
      if (this.connection() === name) this.load();
      if (sum.requests_created.length || sum.actions_added.length)
        this.changed.emit();
    };
    step(0);
  }
}
