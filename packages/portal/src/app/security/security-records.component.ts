import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  Input,
  Output,
  computed,
  inject,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { RouterLink } from "@angular/router";

import { AgChipComponent } from "../agents/chip.component";
import { RuntimeConfigService } from "../shared/runtime-config.service";
import { UiService } from "../shared/ui.service";
import { IconComponent } from "../shared/ui/icon.component";
import { SecurityApiService } from "./security-api.service";
import {
  RecordSeed,
  SecurityRecordFormComponent,
} from "./security-record-form.component";
import {
  AuthRecord,
  OverviewEnvironment,
  RECORD_STATE_META,
  RecordNext,
  RecordState,
  RecordTarget,
  SecurityState,
  StopState,
  TECHNIQUE_LABEL,
  ago,
  recordNext,
  refusalText,
  startCall,
  targetLabel,
  when,
} from "./security.model";
import { SECURITY_STYLES } from "./security.styles";

/** What the page's path asks the list to do. */
export type RecordsAsk = { kind: "new" } | { kind: "show"; state: RecordState };

/**
 * Authorisations: the records that allow a security run. Under every record
 * one line says what it waits for or what it allows, so the list itself tells
 * what to do. The form that creates a draft is its own component. Every rule
 * is the server's: a refusal is shown in its own words under its row.
 */
@Component({
  selector: "app-security-records",
  standalone: true,
  imports: [
    FormsModule,
    RouterLink,
    IconComponent,
    AgChipComponent,
    SecurityRecordFormComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="bar">
      <input
        type="search"
        class="bar__search"
        placeholder="Find by name, owner, host or id"
        aria-label="Find a record"
        [ngModel]="query()"
        (ngModelChange)="query.set($event)"
      />
      <select
        aria-label="Environment"
        [ngModel]="envFilter()"
        (ngModelChange)="pickEnv.emit($event)"
      >
        <option value="">All environments</option>
        @for (e of filterEnvs(); track e) {
          <option [value]="e">{{ e }}</option>
        }
      </select>
      <select
        aria-label="State"
        [ngModel]="stateFilter()"
        (ngModelChange)="stateFilter.set($event)"
      >
        <option value="">All states</option>
        @for (s of states; track s) {
          <option [value]="s">{{ stateMeta[s].label }}</option>
        }
      </select>
      <span class="muted">{{ shown().length }} of {{ records.length }}</span>
      <span class="spacer"></span>
      @if (!creating()) {
        <button
          class="btn btn--primary"
          [disabled]="!canCreate"
          [title]="
            canCreate
              ? 'Create a draft. A second person approves it.'
              : 'Only an admin or an operator creates a record'
          "
          (click)="open()"
        >
          <pp-icon name="plus" [size]="14" /> New record
        </button>
      }
    </div>

    @if (creating()) {
      <!-- a new seed makes a new form: the form reads its seed once -->
      @for (s of [seed()]; track s) {
        <app-security-record-form
          [environments]="environments"
          [state]="state"
          [records]="records"
          [seed]="s"
          (saved)="onSaved($event)"
          (cancelled)="creating.set(false)"
        />
      }
    }

    <!-- ---------------------------------------------------- the list -->
    @if (shown().length) {
      <div class="grid">
        <table>
          <thead>
            <tr>
              <th>Record</th>
              <th>State</th>
              <th>Environment</th>
              <th>Targets</th>
              <th>Valid until</th>
              <th>People</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            @for (r of shown(); track r.id) {
              <tr [class.open]="openId() === r.id">
                <td>
                  <span class="name">{{ r.name }}</span>
                  <span class="sub">Owner: {{ r.owner }}</span>
                </td>
                <td>
                  <app-ag-chip
                    [tone]="stateMeta[r.state].tone"
                    [icon]="stateMeta[r.state].icon"
                    [hint]="stateMeta[r.state].hint"
                    >{{ stateMeta[r.state].label }}</app-ag-chip
                  >
                  @if (r.untrusted) {
                    <span
                      class="sub"
                      title="Approved while identities were not trusted on this installation. Loopback targets only."
                      >dev mode</span
                    >
                  }
                </td>
                <td class="mono">{{ r.environment }}</td>
                <td>
                  @for (t of r.targets.slice(0, 2); track $index) {
                    <span class="mono line">{{ target(t) }}</span>
                  }
                  @if (r.targets.length > 2) {
                    <span class="sub">and {{ r.targets.length - 2 }} more</span>
                  }
                </td>
                <td>
                  <span class="line" [title]="r.not_after">{{
                    date(r.not_after)
                  }}</span>
                  <span class="sub">{{ rel(r.not_after) }}</span>
                </td>
                <td>
                  <span class="line">Created by {{ r.created_by }}</span>
                  @if (r.approved_by) {
                    <span class="sub">Approved by {{ r.approved_by }}</span>
                  }
                  @if (r.revoked_by) {
                    <span class="sub">Revoked by {{ r.revoked_by }}</span>
                  }
                </td>
                <td class="ops">
                  @if (r.status === "draft") {
                    <button
                      class="btn btn--primary"
                      [disabled]="busy() || !!approveBlock(r)"
                      [title]="
                        approveBlock(r) ||
                        'Freeze this record and allow runs under it'
                      "
                      (click)="approve(r)"
                    >
                      <pp-icon name="check" [size]="14" /> Approve
                    </button>
                  }
                  @if (r.status !== "revoked") {
                    <button
                      class="btn btn--danger"
                      [disabled]="busy() || !canRevoke"
                      [title]="
                        canRevoke
                          ? 'Withdraw this record. Final.'
                          : 'Only an admin, an operator or the security role revokes'
                      "
                      (click)="revoke(r)"
                    >
                      Revoke
                    </button>
                  }
                  <button
                    class="btn btn--ghost"
                    [attr.aria-expanded]="openId() === r.id"
                    (click)="toggle(r.id)"
                  >
                    {{ openId() === r.id ? "Hide" : "Details" }}
                  </button>
                </td>
              </tr>
              @if (next(r); as n) {
                <tr class="follow">
                  <td colspan="7">
                    <span class="next" [attr.data-tone]="n.tone">
                      <pp-icon [name]="n.icon" [size]="14" />
                      <span>{{ n.text }}</span>
                      @switch (n.action) {
                        @case ("environments") {
                          <a class="btn btn--ghost" routerLink="/environments"
                            >Open Environments</a
                          >
                        }
                        @case ("users") {
                          <a class="btn btn--ghost" routerLink="/users"
                            >Open Users</a
                          >
                        }
                        @case ("copy") {
                          <button
                            class="btn btn--ghost"
                            [disabled]="!canCreate"
                            [title]="
                              canCreate
                                ? 'Open the form with the values of this record'
                                : 'Only an admin or an operator creates a record'
                            "
                            (click)="copyAsNew(r)"
                          >
                            <pp-icon name="copy" [size]="14" /> Copy as new
                          </button>
                        }
                        @case ("api") {
                          <button
                            class="btn btn--ghost"
                            (click)="
                              callId.set(callId() === r.id ? null : r.id)
                            "
                          >
                            {{
                              callId() === r.id
                                ? "Hide the call"
                                : "Show the call"
                            }}
                          </button>
                        }
                      }
                    </span>
                    @if (callId() === r.id) {
                      <div class="call">
                        <pre class="mono">{{ call(r) }}</pre>
                        <div class="call__side">
                          <button class="btn" (click)="copy(call(r))">
                            <pp-icon name="copy" [size]="14" /> Copy
                          </button>
                          <span class="muted"
                            >Put the ids of saved scenarios that use the hosts
                            of this record (open a scenario from the Scenarios
                            page: its id is the last part of the address).
                            <code>$TOKEN</code> is the sign-in token of the
                            person who starts: an admin or operator{{
                              untrusted ? "" : ", not " + r.approved_by
                            }}. A run that would connect anywhere else is
                            refused before it connects.</span
                          >
                        </div>
                      </div>
                    }
                  </td>
                </tr>
              }
              @if (refusal()?.id === r.id) {
                <tr class="follow">
                  <td colspan="7">
                    <span class="note note--bad" role="alert">
                      <pp-icon name="alert-circle" [size]="14" />
                      <span>Refused: {{ refusal()?.text }}</span>
                    </span>
                  </td>
                </tr>
              }
              @if (openId() === r.id) {
                <tr class="follow">
                  <td colspan="7">
                    <dl class="facts">
                      <div>
                        <dt>Record id</dt>
                        <dd class="mono">{{ r.id }}</dd>
                      </div>
                      <div>
                        <dt>Content hash</dt>
                        <dd class="mono wrap">
                          {{
                            r.content_hash ||
                              "None yet. A record gets its hash at approval."
                          }}
                        </dd>
                      </div>
                      <div>
                        <dt>Window</dt>
                        <dd>
                          {{ date(r.not_before) }} to {{ date(r.not_after) }}
                        </dd>
                      </div>
                      <div>
                        <dt>Limits per run</dt>
                        <dd>
                          {{ r.limits.max_rps }} requests per second,
                          {{ r.limits.max_requests }} requests,
                          {{ r.limits.max_duration_s }} seconds
                        </dd>
                      </div>
                      <div>
                        <dt>Targets</dt>
                        <dd>
                          @for (t of r.targets; track $index) {
                            <span class="line">
                              <span class="mono">{{ target(t) }}</span>
                              @if (t.addresses?.length) {
                                <span class="muted">
                                  frozen at {{ t.addresses?.join(", ") }}</span
                                >
                              } @else if (r.status === "draft") {
                                <span class="muted"> resolved at approval</span>
                              }
                            </span>
                          }
                        </dd>
                      </div>
                      <div>
                        <dt>Test card ranges</dt>
                        <dd>
                          @for (c of r.test_card_ranges; track c.name) {
                            <span class="line"
                              >{{ c.name }}
                              <span class="mono muted"
                                >BIN {{ c.bin
                                }}{{
                                  c.length ? ", " + c.length + " digits" : ""
                                }}</span
                              ></span
                            >
                          } @empty {
                            None. A run stops at the first card number it would
                            send.
                          }
                        </dd>
                      </div>
                      <div>
                        <dt>Techniques</dt>
                        <dd>
                          {{ techniqueList(r) || "None" }}
                        </dd>
                      </div>
                      <div>
                        <dt>History</dt>
                        <dd>
                          <span class="line"
                            >Created by {{ r.created_by }},
                            {{ date(r.created_at) }}</span
                          >
                          @if (r.approved_by) {
                            <span class="line"
                              >Approved by {{ r.approved_by }},
                              {{ date(r.approved_at) }}</span
                            >
                          }
                          @if (r.revoked_by) {
                            <span class="line"
                              >Revoked by {{ r.revoked_by }},
                              {{ date(r.revoked_at) }}</span
                            >
                          }
                        </dd>
                      </div>
                    </dl>
                  </td>
                </tr>
              }
            }
          </tbody>
        </table>
      </div>
    } @else if (records.length) {
      <div class="empty">
        <strong>No record matches the filter.</strong>
        Clear the search, the environment or the state above.
      </div>
    } @else if (!creating()) {
      <div class="empty">
        <strong>No authorisation record yet.</strong>
        Nothing can be attacked without one. A record names the exact hosts a
        run may connect to, and a person with the security role approves it.
        <span class="empty__act">
          <button
            class="btn btn--primary"
            [disabled]="!canCreate"
            [title]="
              canCreate ? '' : 'Only an admin or an operator creates a record'
            "
            (click)="open()"
          >
            <pp-icon name="plus" [size]="14" /> New record
          </button>
          @if (!canCreate) {
            <span class="muted"
              >Only an admin or an operator creates a record.</span
            >
          }
        </span>
      </div>
    }
  `,
  styles: [
    SECURITY_STYLES,
    `
      :host {
        display: flex;
        flex-direction: column;
        gap: 12px;
      }
      .bar {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
      }
      .bar__search {
        flex: 1 1 240px;
        max-width: 360px;
      }
      .spacer {
        flex: 1;
      }
      .next {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
        font-size: 12.5px;
        line-height: 1.45;
        color: var(--text-secondary);
        padding: 6px 10px;
        border-radius: var(--radius-md, 8px);
        background: var(--bg-muted);
      }
      .next > pp-icon {
        flex: none;
        color: var(--text-muted);
      }
      .next > span {
        flex: 1 1 320px;
      }
      .next[data-tone="brand"] {
        background: color-mix(in srgb, var(--brand) 8%, transparent);
        color: var(--text-primary);
      }
      .next[data-tone="brand"] > pp-icon {
        color: var(--brand);
      }
      .next[data-tone="success"] > pp-icon {
        color: var(--color-success);
      }
      .next[data-tone="warning"] {
        background: color-mix(in srgb, var(--color-warning) 9%, transparent);
      }
      .next[data-tone="warning"] > pp-icon {
        color: var(--color-warning);
      }
      .next[data-tone="info"] > pp-icon {
        color: var(--color-info, var(--brand));
      }
      .call {
        display: grid;
        grid-template-columns: minmax(0, 1fr) minmax(200px, 320px);
        gap: 12px;
        margin-top: 8px;
      }
      .call pre {
        margin: 0;
        padding: 10px 12px;
        border-radius: var(--radius-md, 8px);
        background: var(--bg-muted);
        overflow-x: auto;
        white-space: pre;
      }
      .call__side {
        display: flex;
        flex-direction: column;
        align-items: flex-start;
        gap: 6px;
      }
      .empty__act {
        display: flex;
        align-items: center;
        justify-content: center;
        gap: 10px;
        margin-top: 12px;
      }
      .line {
        display: block;
      }
      td .line,
      td .sub {
        white-space: nowrap;
      }
      td:first-child .name,
      td:first-child .sub,
      .facts .line {
        white-space: normal;
      }
      td.ops .btn {
        margin-left: 6px;
      }
      tr.open > td {
        background: color-mix(in srgb, var(--brand) 5%, transparent);
      }
      tr.follow > td {
        border-top: none;
        padding-top: 0;
      }
      .facts {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 10px 24px;
        margin: 4px 0 6px;
        padding: 12px 14px;
        border-radius: var(--radius-md, 8px);
        background: var(--bg-muted);
      }
      .facts dt {
        font-size: 11px;
        font-weight: 600;
        letter-spacing: 0.04em;
        text-transform: uppercase;
        color: var(--text-muted);
        margin-bottom: 2px;
      }
      .facts dd {
        margin: 0;
        font-size: 13px;
      }
      .wrap {
        overflow-wrap: anywhere;
      }
      @media (max-width: 900px) {
        .facts,
        .call {
          grid-template-columns: 1fr;
        }
      }
    `,
  ],
})
export class SecurityRecordsComponent {
  private readonly api = inject(SecurityApiService);
  private readonly ui = inject(UiService);
  private readonly cfg = inject(RuntimeConfigService);

  private readonly rows = signal<AuthRecord[]>([]);
  @Input() set recordList(value: AuthRecord[]) {
    this.rows.set(value ?? []);
  }
  get records(): AuthRecord[] {
    return this.rows();
  }
  @Input() environments: OverviewEnvironment[] = [];
  @Input() state: SecurityState | null = null;
  @Input() roles: string[] = [];
  @Input() username = "";
  @Input() now = Date.now();
  @Input() stopped: StopState | null = null;
  /** Users who hold the security role, or null when that is not known. */
  @Input() approvers: string[] | null = null;
  private readonly env = signal("");
  /** The environment filter lives in the URL (`?env=`), owned by the page. */
  @Input() set environmentFilter(value: string) {
    this.env.set(value ?? "");
  }
  /**
   * An ask from the page's path ("New record", "Show the drafts"). Handled
   * once: the page takes it back when `asked` fires.
   */
  @Input() set ask(a: RecordsAsk | null) {
    if (!a) return;
    if (a.kind === "new") this.open();
    else {
      this.stateFilter.set(a.state);
      const first = this.rows().find((r) => r.state === a.state);
      if (a.state === "approved" && first) this.callId.set(first.id);
    }
    queueMicrotask(() => this.asked.emit());
  }
  @Output() readonly asked = new EventEmitter<void>();
  @Output() readonly pickEnv = new EventEmitter<string>();
  /** A record was created, approved or revoked: the page reads again. */
  @Output() readonly changed = new EventEmitter<void>();

  readonly envFilter = this.env.asReadonly();
  readonly query = signal("");
  readonly stateFilter = signal<RecordState | "">("");
  readonly creating = signal(false);
  readonly busy = signal(false);
  readonly openId = signal<string | null>(null);
  /** What the form starts from: an environment, or a record to copy. */
  readonly seed = signal<RecordSeed>({});
  /** The approved record whose start call is shown. */
  readonly callId = signal<string | null>(null);
  readonly refusal = signal<{ id: string; text: string } | null>(null);

  readonly stateMeta = RECORD_STATE_META;
  readonly states: RecordState[] = [
    "draft",
    "approved",
    "not_yet_valid",
    "expired",
    "revoked",
  ];

  readonly filterEnvs = computed(() =>
    [...new Set(this.rows().map((r) => r.environment))].sort(),
  );

  readonly shown = computed(() => {
    const q = this.query().trim().toLowerCase();
    const env = this.env();
    const state = this.stateFilter();
    return this.rows().filter(
      (r) =>
        (!env || r.environment === env) &&
        (!state || r.state === state) &&
        (!q ||
          [r.name, r.owner, r.id, r.environment, ...r.targets.map(targetLabel)]
            .join(" ")
            .toLowerCase()
            .includes(q)),
    );
  });

  get untrusted(): boolean {
    return !!this.state?.untrusted;
  }
  get canCreate(): boolean {
    return this.has("admin", "operator");
  }
  get canRevoke(): boolean {
    return this.has("admin", "operator", "security");
  }

  private has(...wanted: string[]): boolean {
    return wanted.some((r) => this.roles.includes(r));
  }

  label(technique: string): string {
    return TECHNIQUE_LABEL[technique] ?? technique;
  }
  techniqueList(r: AuthRecord): string {
    return r.techniques.map((t) => this.label(t)).join(", ");
  }
  target(t: RecordTarget): string {
    return targetLabel(t);
  }
  rel(iso: string | null | undefined): string {
    return ago(iso, this.now);
  }
  date(iso: string | null | undefined): string {
    return when(iso);
  }

  /** Why this person cannot approve this draft, or "" when they can. */
  approveBlock(r: AuthRecord): string {
    if (!this.roles.includes("security"))
      return "Approval needs a person with the security role";
    if (!this.untrusted && r.created_by === this.username)
      return "You created this record, so a second person with the security role approves it";
    return "";
  }

  /** The line under a record: what it waits for, or what it allows. */
  next(r: AuthRecord): RecordNext {
    return recordNext(r, {
      environments: this.environments,
      stopped: this.stopped,
      untrusted: this.untrusted,
      roles: this.roles,
      username: this.username,
      approvers: this.approvers,
    });
  }

  /** The start call with a full address (behind nginx the base is a path). */
  call(r: AuthRecord): string {
    const base = this.cfg.runApiBase;
    return startCall(
      /^https?:\/\//.test(base) ? base : `${location.origin}${base}`,
      r.id,
    );
  }

  copy(text: string): void {
    navigator.clipboard?.writeText(text).then(
      () => this.ui.toast("success", "Copied."),
      () => this.ui.toast("error", "The browser refused to copy."),
    );
  }

  /** Open the form, for the environment of the filter if there is one. */
  open(): void {
    this.seed.set({ environment: this.env() });
    this.creating.set(true);
  }

  /** Open the form with the values of a record that is over. */
  copyAsNew(r: AuthRecord): void {
    this.seed.set({ from: r });
    this.creating.set(true);
  }

  onSaved(r: AuthRecord): void {
    this.creating.set(false);
    this.openId.set(r.id);
    this.ui.toast("success", `Draft "${r.name}" saved. It waits for approval.`);
    this.changed.emit();
  }

  toggle(id: string): void {
    this.openId.update((open) => (open === id ? null : id));
  }

  async approve(r: AuthRecord): Promise<void> {
    const ok = await this.ui.confirm(
      `Approve "${r.name}"? Security runs may then connect to ` +
        `${r.targets.map(targetLabel).join(", ")} in ${r.environment} ` +
        `until ${when(r.not_after)}. The record cannot be changed afterwards.`,
      { title: "Approve authorisation record", confirmLabel: "Approve" },
    );
    if (!ok) return;
    this.act(r, this.api.approveRecord(r.id), "approved");
  }

  async revoke(r: AuthRecord): Promise<void> {
    const ok = await this.ui.confirm(
      `Revoke "${r.name}"? This is final. Runs that use it stop now and ` +
        `nothing starts under it again.`,
      {
        title: "Revoke authorisation record",
        confirmLabel: "Revoke",
        danger: true,
      },
    );
    if (!ok) return;
    this.act(r, this.api.revokeRecord(r.id), "revoked");
  }

  private act(
    r: AuthRecord,
    call: ReturnType<SecurityApiService["approveRecord"]>,
    done: string,
  ): void {
    this.busy.set(true);
    this.refusal.set(null);
    call.subscribe({
      next: () => {
        this.busy.set(false);
        this.ui.toast("success", `Record "${r.name}" ${done}.`);
        this.changed.emit();
      },
      error: (err) => {
        this.busy.set(false);
        const text = refusalText(err, `The record was not ${done}`);
        this.refusal.set({ id: r.id, text });
        this.ui.toast("error", text);
        this.changed.emit();
      },
    });
  }
}
