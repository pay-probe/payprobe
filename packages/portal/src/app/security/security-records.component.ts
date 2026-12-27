import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  Input,
  OnInit,
  Output,
  computed,
  inject,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { RouterLink } from "@angular/router";

import { AgChipComponent } from "../agents/chip.component";
import { UiService } from "../shared/ui.service";
import { IconComponent } from "../shared/ui/icon.component";
import { TestDataService } from "../test-data/test-data.service";
import { SecurityApiService } from "./security-api.service";
import {
  AuthRecord,
  ChipMeta,
  OverviewEnvironment,
  RECORD_STATE_META,
  RecordDraft,
  RecordState,
  RecordTarget,
  SecurityState,
  TECHNIQUE_LABEL,
  ago,
  classMeta,
  localInputValue,
  parseTarget,
  refusalText,
  targetLabel,
  when,
} from "./security.model";
import { SECURITY_STYLES } from "./security.styles";

const DEFAULT_LIMITS = { max_rps: 5, max_requests: 1000, max_duration_s: 300 };
const DEFAULT_DAYS = 7;

interface TargetRow {
  scheme: string;
  address: string;
}

/**
 * Authorisations: the records that allow a security run, and the form that
 * creates a draft. Every rule is the server's: a refusal is shown in its own
 * words under the row or the form it belongs to.
 */
@Component({
  selector: "app-security-records",
  standalone: true,
  imports: [FormsModule, RouterLink, IconComponent, AgChipComponent],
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

    <!-- ---------------------------------------------------- the form -->
    @if (creating()) {
      <section class="card" aria-label="New authorisation record">
        <div class="card__head">
          <h3>New authorisation record</h3>
          <app-ag-chip tone="info" icon="pencil" [hint]="stateMeta.draft.hint"
            >Draft</app-ag-chip
          >
          <span class="spacer"></span>
          <span class="muted"
            >Saved as a draft. It allows nothing until a second person approves
            it.</span
          >
        </div>

        <div class="form">
          <label class="f">
            <span>Name</span>
            <input
              [(ngModel)]="name"
              maxlength="200"
              placeholder="Acquirer host, January test window"
            />
          </label>
          <label class="f">
            <span>Owner</span>
            <input
              [(ngModel)]="owner"
              maxlength="200"
              placeholder="The team that owns the target"
            />
            <small>The team or person who answers for the systems named.</small>
          </label>
          <label class="f">
            <span>Environment</span>
            <select [(ngModel)]="environment">
              <option value="" disabled>Pick an environment</option>
              @for (e of environments; track e.name) {
                <option
                  [value]="e.name"
                  [disabled]="e.classification === 'production'"
                >
                  {{ e.label }} ({{ cls(e).label }})
                </option>
              }
            </select>
            @if (!environments.length) {
              <small
                >No environment in the registry. Create one on the
                <a routerLink="/environments">Environments</a> page.</small
              >
            } @else if (picked(); as p) {
              @if (p.classification !== "test") {
                <small class="warn"
                  >{{ p.label }} is unclassified. The draft can be saved.
                  Approval is refused until an admin classifies it as test on
                  the
                  <a routerLink="/environments">Environments</a> page.</small
                >
              }
            }
          </label>
          <label class="f">
            <span>Valid until</span>
            <input
              type="datetime-local"
              [(ngModel)]="notAfter"
              [max]="latest"
            />
            <small
              >Your local time. At most {{ ceilings.record_max_days }} days from
              now. After it, nothing starts under the record.</small
            >
          </label>
        </div>

        <div class="block">
          <div class="block__head">
            <strong>Targets</strong>
            <span class="muted"
              >The exact hosts and ports a run may connect to. No wildcard, no
              range.</span
            >
          </div>
          @for (t of targets(); track $index; let i = $index) {
            <div class="target">
              <select
                [ngModel]="t.scheme"
                (ngModelChange)="setTarget(i, { scheme: $event })"
                [attr.aria-label]="'Protocol of target ' + (i + 1)"
              >
                @for (s of schemes; track s) {
                  <option [value]="s">{{ s }}</option>
                }
              </select>
              <input
                class="mono"
                [ngModel]="t.address"
                (ngModelChange)="setTarget(i, { address: $event })"
                placeholder="host.test.example:8583"
                [attr.aria-label]="'Host and port of target ' + (i + 1)"
                [class.bad]="t.address && !parsed(t)"
              />
              <button
                class="btn btn--ghost"
                [disabled]="targets().length === 1"
                title="Remove this target"
                (click)="removeTarget(i)"
              >
                <pp-icon name="x" [size]="14" />
              </button>
              @if (t.address && !parsed(t)) {
                <small class="warn target__msg"
                  >Write it as host:port, for example 127.0.0.1:8583.</small
                >
              }
            </div>
          }
          <div>
            <button class="btn" (click)="addTarget()">
              <pp-icon name="plus" [size]="14" /> Add a target
            </button>
          </div>
          <p class="note">
            <pp-icon name="info" [size]="14" />
            <span
              >Approval resolves each host once and freezes its addresses. A
              host of a payment provider is refused, its sandbox too.
              @if (untrusted) {
                This installation is in dev mode, so only this machine
                (127.0.0.1, localhost) can be approved.
              }
            </span>
          </p>
        </div>

        <div class="block">
          <div class="block__head">
            <strong>Limits per run</strong>
            <span class="muted"
              >A run stops by itself when it reaches one of them.</span
            >
          </div>
          <div class="form form--3">
            <label class="f" [class.changed]="maxRps !== defaults.max_rps">
              <span>Requests per second</span>
              <input
                type="number"
                min="1"
                [max]="ceilings.max_rps"
                [(ngModel)]="maxRps"
              />
              <small
                >1 to {{ ceilings.max_rps }}. Default
                {{ defaults.max_rps }}.</small
              >
            </label>
            <label
              class="f"
              [class.changed]="maxRequests !== defaults.max_requests"
            >
              <span>Requests in total</span>
              <input
                type="number"
                min="1"
                [max]="ceilings.max_requests"
                [(ngModel)]="maxRequests"
              />
              <small
                >1 to {{ ceilings.max_requests }}. Default
                {{ defaults.max_requests }}.</small
              >
            </label>
            <label
              class="f"
              [class.changed]="maxDuration !== defaults.max_duration_s"
            >
              <span>Duration, seconds</span>
              <input
                type="number"
                min="1"
                [max]="ceilings.max_duration_s"
                [(ngModel)]="maxDuration"
              />
              <small
                >1 to {{ ceilings.max_duration_s }}. Default
                {{ defaults.max_duration_s }}.</small
              >
            </label>
          </div>
        </div>

        <div class="block">
          <div class="block__head">
            <strong>Test card ranges</strong>
            <span class="muted"
              >{{ ranges().length }} picked. A run stops before it sends a card
              number outside them.</span
            >
          </div>
          @if (binRanges().length) {
            <div class="picks">
              @for (b of binRanges(); track b.name) {
                <label class="pick">
                  <input
                    type="checkbox"
                    [checked]="ranges().includes(b.name)"
                    (change)="toggleRange(b.name)"
                  />
                  <span>
                    <span class="name">{{ b.name }}</span>
                    <span class="sub mono"
                      >BIN {{ b.bin }}, {{ b.length }} digits{{
                        b.brand ? ", " + b.brand : ""
                      }}</span
                    >
                  </span>
                </label>
              }
            </div>
          } @else {
            <p class="note">
              <pp-icon name="info" [size]="14" />
              <span
                >No BIN range is registered. Register your test ranges under
                <a routerLink="/test-data">Test data</a>. With no range picked,
                a run stops at the first card number it would send.</span
              >
            </p>
          }
        </div>

        <details class="fold">
          <summary>
            <pp-icon name="zap" [size]="14" /> Techniques
            <span class="muted">{{ techniques().length }} picked</span>
          </summary>
          <p class="note">
            <pp-icon name="info" [size]="14" />
            <span
              >No attack technique is built in this release. A run under this
              record sends the saved scenarios as they are, inside the fences
              above. Picking a technique here allows it for the day it exists,
              for as long as the record is valid.</span
            >
          </p>
          <div class="picks">
            @for (t of allTechniques; track t) {
              <label class="pick">
                <input
                  type="checkbox"
                  [checked]="techniques().includes(t)"
                  (change)="toggleTechnique(t)"
                />
                <span>{{ label(t) }}</span>
              </label>
            }
          </div>
        </details>

        @if (formError()) {
          <p class="note note--bad" role="alert">
            <pp-icon name="alert-circle" [size]="14" />
            <span>{{ formError() }}</span>
          </p>
        }
        <div class="actions">
          <button class="btn" [disabled]="busy()" (click)="creating.set(false)">
            Cancel
          </button>
          <button
            class="btn btn--primary"
            [disabled]="busy() || !!missing()"
            [title]="missing() || ''"
            (click)="save()"
          >
            Save draft
          </button>
          @if (missing()) {
            <span class="muted">{{ missing() }}</span>
          }
        </div>
      </section>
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
              @if (r.status === "draft" && approveBlock(r)) {
                <tr class="follow">
                  <td colspan="7">
                    <span class="note">
                      <pp-icon name="info" [size]="14" />
                      <span>Waits for approval. {{ approveBlock(r) }}.</span>
                    </span>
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
        Nothing can be attacked without one. An admin or an operator creates a
        draft with New record, and a second person with the security role
        approves it.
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
      .form {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 12px 16px;
      }
      .form--3 {
        grid-template-columns: repeat(3, minmax(0, 1fr));
      }
      .block {
        display: flex;
        flex-direction: column;
        gap: 8px;
        padding-top: 12px;
        border-top: 1px solid var(--border);
      }
      .block__head {
        display: flex;
        align-items: baseline;
        gap: 10px;
        flex-wrap: wrap;
        font-size: 13px;
      }
      .target {
        display: grid;
        grid-template-columns: 110px minmax(0, 420px) max-content;
        gap: 8px;
        align-items: center;
      }
      .target__msg {
        grid-column: 2 / -1;
      }
      input.bad {
        border-color: var(--color-danger);
      }
      .warn {
        color: var(--color-warning);
      }
      small.warn {
        font-size: 12px;
        line-height: 1.4;
      }
      .changed {
        padding-left: 8px;
        border-left: 3px solid var(--brand);
      }
      .picks {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
        gap: 6px 14px;
      }
      .pick {
        display: flex;
        align-items: flex-start;
        gap: 8px;
        font-size: 13px;
        cursor: pointer;
      }
      .pick input {
        margin-top: 3px;
      }
      .pick .sub {
        display: block;
        color: var(--text-muted);
      }
      .actions {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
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
        .form,
        .form--3,
        .facts {
          grid-template-columns: 1fr;
        }
        .target {
          grid-template-columns: 90px minmax(0, 1fr) max-content;
        }
      }
    `,
  ],
})
export class SecurityRecordsComponent implements OnInit {
  private readonly api = inject(SecurityApiService);
  private readonly ui = inject(UiService);
  private readonly testData = inject(TestDataService);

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
  private readonly env = signal("");
  /** The environment filter lives in the URL (`?env=`), owned by the page. */
  @Input() set environmentFilter(value: string) {
    this.env.set(value ?? "");
  }
  @Output() readonly pickEnv = new EventEmitter<string>();
  /** A record was created, approved or revoked: the page reads again. */
  @Output() readonly changed = new EventEmitter<void>();

  readonly envFilter = this.env.asReadonly();
  readonly query = signal("");
  readonly stateFilter = signal<RecordState | "">("");
  readonly creating = signal(false);
  readonly busy = signal(false);
  readonly openId = signal<string | null>(null);
  readonly formError = signal("");
  readonly refusal = signal<{ id: string; text: string } | null>(null);
  readonly binRanges = this.testData.binRanges;

  readonly stateMeta = RECORD_STATE_META;
  readonly states: RecordState[] = [
    "draft",
    "approved",
    "not_yet_valid",
    "expired",
    "revoked",
  ];
  readonly defaults = DEFAULT_LIMITS;

  // the draft being typed
  name = "";
  owner = "";
  environment = "";
  notAfter = localInputValue(DEFAULT_DAYS);
  latest = localInputValue(30);
  maxRps = DEFAULT_LIMITS.max_rps;
  maxRequests = DEFAULT_LIMITS.max_requests;
  maxDuration = DEFAULT_LIMITS.max_duration_s;
  readonly targets = signal<TargetRow[]>([{ scheme: "tcp", address: "" }]);
  readonly ranges = signal<string[]>([]);
  readonly techniques = signal<string[]>([]);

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

  ngOnInit(): void {
    this.testData.reloadBinRanges();
  }

  get ceilings(): SecurityState["ceilings"] {
    return (
      this.state?.ceilings ?? {
        max_rps: 50,
        max_requests: 20000,
        max_duration_s: 1800,
        record_max_days: 30,
      }
    );
  }
  get schemes(): string[] {
    return this.state?.schemes ?? ["tcp", "http", "https"];
  }
  get allTechniques(): string[] {
    return this.state?.techniques ?? [];
  }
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

  cls(e: OverviewEnvironment): ChipMeta {
    return classMeta(e.classification);
  }
  picked(): OverviewEnvironment | undefined {
    return this.environments.find((e) => e.name === this.environment);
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
  parsed(t: TargetRow): RecordTarget | null {
    return parseTarget(t.scheme, t.address);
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

  /** What the form still needs, in words, or "" when it can be saved. */
  missing(): string {
    if (!this.name.trim()) return "Give the record a name";
    if (!this.owner.trim()) return "Name the owner of the target";
    if (!this.environment) return "Pick an environment";
    const rows = this.targets().filter((t) => t.address.trim());
    if (!rows.length) return "Add at least one target";
    if (rows.some((t) => !this.parsed(t)))
      return "A target is not written as host:port";
    if (!this.notAfter) return "Set until when the record is valid";
    return "";
  }

  open(): void {
    this.name = "";
    this.owner = "";
    this.environment =
      this.environments.find((e) => e.name === this.env())?.classification ===
      "production"
        ? ""
        : this.env();
    this.notAfter = localInputValue(
      Math.min(DEFAULT_DAYS, this.ceilings.record_max_days),
    );
    this.latest = localInputValue(this.ceilings.record_max_days);
    this.maxRps = DEFAULT_LIMITS.max_rps;
    this.maxRequests = DEFAULT_LIMITS.max_requests;
    this.maxDuration = DEFAULT_LIMITS.max_duration_s;
    this.targets.set([{ scheme: this.schemes[0] ?? "tcp", address: "" }]);
    this.ranges.set([]);
    this.techniques.set([]);
    this.formError.set("");
    this.testData.reloadBinRanges();
    this.creating.set(true);
  }

  addTarget(): void {
    this.targets.update((l) => [
      ...l,
      { scheme: l[l.length - 1]?.scheme ?? "tcp", address: "" },
    ]);
  }
  removeTarget(index: number): void {
    this.targets.update((l) => l.filter((_, i) => i !== index));
  }
  setTarget(index: number, patch: Partial<TargetRow>): void {
    this.targets.update((l) =>
      l.map((t, i) => (i === index ? { ...t, ...patch } : t)),
    );
  }
  toggleRange(name: string): void {
    this.ranges.update((l) =>
      l.includes(name) ? l.filter((n) => n !== name) : [...l, name],
    );
  }
  toggleTechnique(name: string): void {
    this.techniques.update((l) =>
      l.includes(name) ? l.filter((n) => n !== name) : [...l, name],
    );
  }
  toggle(id: string): void {
    this.openId.update((open) => (open === id ? null : id));
  }

  save(): void {
    if (this.missing() || this.busy()) return;
    const draft: RecordDraft = {
      name: this.name.trim(),
      owner: this.owner.trim(),
      environment: this.environment,
      targets: this.targets()
        .map((t) => this.parsed(t))
        .filter((t): t is RecordTarget => t !== null),
      techniques: this.techniques(),
      test_card_ranges: this.ranges(),
      not_after: new Date(this.notAfter).toISOString(),
      limits: {
        max_rps: Number(this.maxRps),
        max_requests: Number(this.maxRequests),
        max_duration_s: Number(this.maxDuration),
      },
    };
    this.busy.set(true);
    this.formError.set("");
    this.api.createRecord(draft).subscribe({
      next: (r) => {
        this.busy.set(false);
        this.creating.set(false);
        this.openId.set(r.id);
        this.ui.toast(
          "success",
          `Draft "${r.name}" saved. It waits for approval.`,
        );
        this.changed.emit();
      },
      error: (err) => {
        this.busy.set(false);
        this.formError.set(refusalText(err, "The record was not saved"));
      },
    });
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
