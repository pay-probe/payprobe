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
import { IconComponent } from "../shared/ui/icon.component";
import { TestDataService } from "../test-data/test-data.service";
import { SecurityApiService } from "./security-api.service";
import {
  AuthRecord,
  ChipMeta,
  OverviewEnvironment,
  RECORD_STATE_META,
  RecordDraft,
  RecordTarget,
  SecurityState,
  TECHNIQUE_LABEL,
  TargetSuggestion,
  classMeta,
  localInputValue,
  parseTarget,
  refusalText,
  suggestedName,
  targetLabel,
  targetSuggestions,
  when,
} from "./security.model";
import { SECURITY_STYLES } from "./security.styles";

const DEFAULT_LIMITS = { max_rps: 5, max_requests: 1000, max_duration_s: 300 };
const DEFAULT_DAYS = 7;

interface TargetRow {
  scheme: string;
  address: string;
}

/** What the form starts from: an environment, or a record to copy. */
export interface RecordSeed {
  environment?: string;
  from?: AuthRecord;
}

/**
 * The form that creates a draft authorisation record. It fills itself from
 * what the registry already holds: the environment, a name, the owner used
 * before, and the hosts of the environment's connections as picks. Every
 * value stays the person's choice, and every rule is the server's: a refusal
 * is shown in its own words.
 */
@Component({
  selector: "app-security-record-form",
  standalone: true,
  imports: [FormsModule, RouterLink, IconComponent, AgChipComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="card" aria-label="New authorisation record">
      <div class="card__head">
        <h3>New authorisation record</h3>
        <app-ag-chip tone="info" icon="pencil" [hint]="draftHint"
          >Draft</app-ag-chip
        >
        @if (copied()) {
          <span class="muted">Copied from "{{ copied() }}"</span>
        }
        <span class="spacer"></span>
        <span class="muted"
          >Saved as a draft. It allows nothing until it is approved.</span
        >
      </div>

      <!-- 1 -->
      <div class="block block--first">
        <div class="block__head">
          <span class="num">1</span>
          <strong>Which environment, and until when</strong>
        </div>
        <div class="form">
          <label class="f">
            <span>Environment</span>
            <select
              [ngModel]="environment()"
              (ngModelChange)="pickEnvironment($event)"
            >
              <option value="" disabled>Pick an environment</option>
              @for (e of sortedEnvironments(); track e.name) {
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
                  >{{ p.label }} is not marked test. The draft can be saved, but
                  approval is refused until an admin sets its class on the
                  <a routerLink="/environments">Environments</a> page.</small
                >
              } @else {
                <small>Marked test by {{ p.by }}.</small>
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
          <label class="f">
            <span>Name</span>
            <input
              [ngModel]="name()"
              (ngModelChange)="name.set($event); nameTouched = true"
              maxlength="200"
              placeholder="Acquirer host, January test window"
            />
            @if (!nameTouched && name()) {
              <small>Suggested. Change it to what the test is about.</small>
            }
          </label>
          <label class="f">
            <span>Owner</span>
            <input
              [ngModel]="owner()"
              (ngModelChange)="owner.set($event); ownerTouched = true"
              maxlength="200"
              placeholder="The team that owns the target"
            />
            <small
              >The team or person who answers for the systems named.
              @if (!ownerTouched && owner()) {
                Taken from the last record.
              }
            </small>
          </label>
        </div>
      </div>

      <!-- 2 -->
      <div class="block">
        <div class="block__head">
          <span class="num">2</span>
          <strong>Which hosts a run may connect to</strong>
          <span class="muted"
            >{{ targetCount() }} picked. Exact hosts and ports: no wildcard, no
            range.</span
          >
        </div>

        @if (!environment()) {
          <p class="note">
            <pp-icon name="info" [size]="14" />
            <span
              >Pick an environment first. The form then offers the hosts of its
              connections.</span
            >
          </p>
        } @else if (connectionsError()) {
          <p class="note note--bad">
            <pp-icon name="alert-circle" [size]="14" />
            <span
              >The connections of the registry cannot be read ({{
                connectionsError()
              }}). Add the hosts by hand below.</span
            >
          </p>
        } @else if (offered().suggestions.length) {
          <div class="offer__head">
            <span class="muted"
              >From the connections of the registry, with the values of
              {{ picked()?.label || environment() }}. Tick only the hosts this
              test is about.</span
            >
          </div>
          <div class="offer">
            @for (s of offered().suggestions; track s.connection) {
              <label class="pick" [class.pick--off]="!!s.blocked">
                <input
                  type="checkbox"
                  [disabled]="!!s.blocked"
                  [checked]="chosen().includes(key(s))"
                  (change)="toggleSuggestion(s)"
                />
                <span>
                  <span class="name">{{ s.connection }}</span>
                  <span class="sub mono">{{ label(s.target) }}</span>
                  @if (s.overridden) {
                    <span class="sub"
                      >Value of this environment (an override).</span
                    >
                  }
                  @if (s.blocked) {
                    <span class="sub warn">{{ s.blocked }}</span>
                  } @else if (s.warning) {
                    <span class="sub warn">{{ s.warning }}</span>
                  }
                </span>
              </label>
            }
          </div>
          @if (offered().skipped || offered().unreadable) {
            <span class="muted">
              @if (offered().unreadable) {
                {{ offered().unreadable }} tcp or http
                {{
                  offered().unreadable === 1
                    ? "connection has"
                    : "connections have"
                }}
                no fixed host and port here (a variable or an empty value): add
                such a host by hand.
              }
              @if (offered().skipped) {
                {{ offered().skipped }}
                {{
                  offered().skipped === 1
                    ? "connection uses"
                    : "connections use"
                }}
                another adapter. A security run reaches a target through a tcp
                or an http connection only.
              }
            </span>
          }
        } @else {
          <p class="note">
            <pp-icon name="info" [size]="14" />
            <span
              >The registry has no outbound tcp or http connection to offer.
              Create one on the
              <a routerLink="/connections">Connections</a> page, or add the host
              by hand.</span
            >
          </p>
        }

        @for (t of manual(); track $index; let i = $index) {
          <div class="target">
            <select
              [ngModel]="t.scheme"
              (ngModelChange)="setManual(i, { scheme: $event })"
              [attr.aria-label]="'Protocol of target ' + (i + 1)"
            >
              @for (s of schemes; track s) {
                <option [value]="s">{{ s }}</option>
              }
            </select>
            <input
              class="mono"
              [ngModel]="t.address"
              (ngModelChange)="setManual(i, { address: $event })"
              placeholder="127.0.0.1:8583"
              [attr.aria-label]="'Host and port of target ' + (i + 1)"
              [class.bad]="t.address && !parsed(t)"
            />
            <button
              class="btn btn--ghost"
              title="Remove this target"
              (click)="removeManual(i)"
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
          <button class="btn" (click)="addManual()">
            <pp-icon name="plus" [size]="14" /> Add a host by hand
          </button>
        </div>
        <p class="note">
          <pp-icon name="info" [size]="14" />
          <span
            >Approval resolves each host once and freezes its addresses. A host
            of a payment provider is refused, its sandbox too.
            @if (untrusted) {
              <strong>Dev mode:</strong> only this machine can be approved. A
              simulator or a network participant that the orchestrator runs
              listens on 127.0.0.1, so name it as <code>127.0.0.1:port</code>.
            }
          </span>
        </p>
      </div>

      <!-- 3 -->
      <div class="block">
        <div class="block__head">
          <span class="num">3</span>
          <strong>How much traffic per run</strong>
          <span class="muted"
            >A run stops by itself when it reaches one of them. The defaults are
            low on purpose.</span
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

      <!-- 4 -->
      <div class="block">
        <div class="block__head">
          <span class="num">4</span>
          <strong>Which test cards</strong>
          <span class="muted"
            >{{ ranges().length }} picked. A run stops before it sends a card
            number outside them.</span
          >
          @if (binRanges().length > 1) {
            <button class="btn btn--ghost" (click)="pickAllRanges()">
              Pick all
            </button>
          }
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
              <a routerLink="/test-data">Test data</a>. With no range picked, a
              run stops at the first card number it would send. A test that
              sends no card number needs none.</span
            >
          </p>
        }
      </div>

      <details class="fold">
        <summary>
          <pp-icon name="zap" [size]="14" /> Techniques
          <span class="muted">{{ techniques().length }} picked, optional</span>
        </summary>
        <p class="note">
          <pp-icon name="info" [size]="14" />
          <span
            >No attack technique is built in this release. A run under this
            record sends the saved scenarios as they are, inside the fences
            above. Picking a technique here allows it for the day it exists, for
            as long as the record is valid.</span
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
              <span>{{ technique(t) }}</span>
            </label>
          }
        </div>
      </details>

      @if (!missing()) {
        <p class="sum">
          <pp-icon name="clipboard" [size]="15" />
          <span
            >Once approved, a run may connect to
            <strong class="mono">{{ targetSummary() }}</strong> in
            <strong>{{ picked()?.label || environment() }}</strong> until
            <strong>{{ until() }}</strong
            >, at most {{ maxRps }} requests per second,
            {{ maxRequests }} requests and {{ maxDuration }} seconds per
            run.</span
          >
        </p>
      }
      @if (formError()) {
        <p class="note note--bad" role="alert">
          <pp-icon name="alert-circle" [size]="14" />
          <span>{{ formError() }}</span>
        </p>
      }
      <div class="actions">
        <button class="btn" [disabled]="busy()" (click)="cancelled.emit()">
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
          <span class="muted">Still needed: {{ missing() }}.</span>
        }
      </div>
    </section>
  `,
  styles: [
    SECURITY_STYLES,
    `
      :host {
        display: block;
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
      .block--first {
        border-top: none;
        padding-top: 0;
      }
      .block__head {
        display: flex;
        align-items: center;
        gap: 10px;
        flex-wrap: wrap;
        font-size: 13px;
      }
      .num {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 22px;
        height: 22px;
        border-radius: 50%;
        font-size: 12px;
        font-weight: 700;
        color: var(--brand);
        background: color-mix(in srgb, var(--brand) 13%, transparent);
      }
      .offer__head {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        flex-wrap: wrap;
      }
      .offer {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
        gap: 8px;
      }
      .offer .pick {
        padding: 8px 10px;
        border: 1px solid var(--border);
        border-radius: var(--radius-md, 8px);
        background: var(--bg-surface);
      }
      .offer .pick:has(input:checked) {
        border-color: var(--brand);
        background: color-mix(in srgb, var(--brand) 6%, var(--bg-surface));
      }
      .pick--off {
        opacity: 0.7;
        cursor: not-allowed;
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
        flex: none;
        width: 15px;
        height: 15px;
        padding: 0;
        margin: 2px 0 0;
        accent-color: var(--brand);
      }
      .pick .sub {
        display: block;
        color: var(--text-muted);
        font-size: 12px;
        line-height: 1.4;
        overflow-wrap: anywhere;
      }
      .pick .sub.warn {
        color: var(--color-warning);
      }
      .sum {
        display: flex;
        gap: 8px;
        align-items: flex-start;
        margin: 0;
        padding: 10px 12px;
        border-radius: var(--radius-md, 8px);
        background: var(--bg-muted);
        font-size: 13px;
        line-height: 1.5;
      }
      .sum pp-icon {
        flex: none;
        margin-top: 3px;
        color: var(--text-muted);
      }
      .sum .mono {
        overflow-wrap: anywhere;
      }
      .actions {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
      }
      @media (max-width: 900px) {
        .form,
        .form--3 {
          grid-template-columns: 1fr;
        }
        .target {
          grid-template-columns: 90px minmax(0, 1fr) max-content;
        }
      }
    `,
  ],
})
export class SecurityRecordFormComponent implements OnInit {
  private readonly api = inject(SecurityApiService);
  private readonly testData = inject(TestDataService);

  @Input() environments: OverviewEnvironment[] = [];
  @Input() state: SecurityState | null = null;
  /** The records that exist, newest first: the owner used before comes from them. */
  @Input() records: AuthRecord[] = [];
  @Input() seed: RecordSeed = {};
  @Output() readonly saved = new EventEmitter<AuthRecord>();
  @Output() readonly cancelled = new EventEmitter<void>();

  readonly binRanges = this.testData.binRanges;
  readonly defaults = DEFAULT_LIMITS;
  readonly draftHint = RECORD_STATE_META.draft.hint;

  readonly environment = signal("");
  readonly name = signal("");
  readonly owner = signal("");
  nameTouched = false;
  ownerTouched = false;
  notAfter = localInputValue(DEFAULT_DAYS);
  latest = localInputValue(30);
  maxRps = DEFAULT_LIMITS.max_rps;
  maxRequests = DEFAULT_LIMITS.max_requests;
  maxDuration = DEFAULT_LIMITS.max_duration_s;

  /** The connections of the registry as stored, or null until they are read. */
  private readonly connections = signal<Record<string, unknown>[] | null>(null);
  readonly connectionsError = signal("");
  /** Offered targets the person ticked, by their label. */
  readonly chosen = signal<string[]>([]);
  /** Targets typed by hand. */
  readonly manual = signal<TargetRow[]>([]);
  readonly ranges = signal<string[]>([]);
  readonly techniques = signal<string[]>([]);
  readonly copied = signal("");
  readonly busy = signal(false);
  readonly formError = signal("");

  readonly offered = computed(() =>
    targetSuggestions(
      this.connections() ?? [],
      this.environment(),
      this.untrusted,
    ),
  );

  /** Every target of the draft: the ticked offers, then the typed ones. */
  readonly draftTargets = computed<RecordTarget[]>(() => {
    const seen = new Set<string>();
    const out: RecordTarget[] = [];
    const add = (t: RecordTarget | null) => {
      if (!t || seen.has(targetLabel(t))) return;
      seen.add(targetLabel(t));
      out.push(t);
    };
    for (const s of this.offered().suggestions)
      if (!s.blocked && this.chosen().includes(this.key(s))) add(s.target);
    for (const row of this.manual()) add(this.parsed(row));
    return out;
  });
  readonly targetCount = computed(() => this.draftTargets().length);

  ngOnInit(): void {
    this.testData.reloadBinRanges();
    this.notAfter = localInputValue(
      Math.min(DEFAULT_DAYS, this.ceilings.record_max_days),
    );
    this.latest = localInputValue(this.ceilings.record_max_days);

    const from = this.seed.from;
    if (from) {
      this.copied.set(from.name);
      this.owner.set(from.owner);
      this.maxRps = from.limits.max_rps;
      this.maxRequests = from.limits.max_requests;
      this.maxDuration = from.limits.max_duration_s;
      this.techniques.set([...from.techniques]);
      this.ranges.set(from.test_card_ranges.map((c) => c.name));
      this.manual.set(
        from.targets.map((t) => ({
          scheme: t.scheme,
          address: `${t.host}:${t.port}`,
        })),
      );
    }
    this.pickEnvironment(this.startEnvironment(from?.environment));

    this.api.connections().subscribe({
      next: (docs) => {
        this.connections.set(Array.isArray(docs) ? docs : []);
        this.adoptManual();
        if (!this.offered().suggestions.length && !this.manual().length)
          this.addManual();
      },
      error: (err) => {
        this.connections.set([]);
        this.connectionsError.set(refusalText(err, "no answer"));
        if (!this.manual().length) this.addManual();
      },
    });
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

  /** Test environments first, production last. */
  sortedEnvironments(): OverviewEnvironment[] {
    const rank = (e: OverviewEnvironment) =>
      e.classification === "test" ? 0 : e.classification === null ? 1 : 2;
    return [...this.environments].sort(
      (a, b) => rank(a) - rank(b) || a.label.localeCompare(b.label),
    );
  }
  cls(e: OverviewEnvironment): ChipMeta {
    return classMeta(e.classification);
  }
  picked(): OverviewEnvironment | undefined {
    return this.environments.find((e) => e.name === this.environment());
  }
  technique(name: string): string {
    return TECHNIQUE_LABEL[name] ?? name;
  }
  label(t: RecordTarget): string {
    return targetLabel(t);
  }
  key(s: TargetSuggestion): string {
    return targetLabel(s.target);
  }
  parsed(t: TargetRow): RecordTarget | null {
    return parseTarget(t.scheme, t.address);
  }
  until(): string {
    return when(new Date(this.notAfter).toISOString());
  }
  targetSummary(): string {
    return this.draftTargets().map(targetLabel).join(", ");
  }

  /**
   * The environment the form opens with: the one asked for, else the only
   * test environment. With several test environments the person picks.
   */
  private startEnvironment(asked?: string): string {
    const usable = (name?: string) =>
      this.environments.find(
        (e) => e.name === name && e.classification !== "production",
      )?.name;
    const wanted = usable(asked) ?? usable(this.seed.environment);
    if (wanted) return wanted;
    const test = this.environments.filter((e) => e.classification === "test");
    return test.length === 1 ? test[0].name : "";
  }

  pickEnvironment(name: string): void {
    this.environment.set(name ?? "");
    this.chosen.set([]);
    const env = this.picked();
    if (!this.nameTouched) this.name.set(env ? suggestedName(env.label) : "");
    if (!this.ownerTouched && !this.seed.from) {
      const before =
        this.records.find((r) => r.environment === name) ?? this.records[0];
      this.owner.set(before?.owner ?? "");
    }
    this.adoptManual();
  }

  /** A typed target that the registry also offers becomes a ticked offer. */
  private adoptManual(): void {
    const offers = new Map(
      this.offered()
        .suggestions.filter((s) => !s.blocked)
        .map((s) => [this.key(s), s]),
    );
    if (!offers.size) return;
    const keep: TargetRow[] = [];
    const ticked = new Set(this.chosen());
    for (const row of this.manual()) {
      const t = this.parsed(row);
      if (t && offers.has(targetLabel(t))) ticked.add(targetLabel(t));
      else keep.push(row);
    }
    this.manual.set(keep);
    this.chosen.set([...ticked]);
  }

  toggleSuggestion(s: TargetSuggestion): void {
    if (s.blocked) return;
    const k = this.key(s);
    this.chosen.update((l) =>
      l.includes(k) ? l.filter((x) => x !== k) : [...l, k],
    );
  }
  addManual(): void {
    this.manual.update((l) => [
      ...l,
      {
        scheme: l[l.length - 1]?.scheme ?? this.schemes[0] ?? "tcp",
        address: "",
      },
    ]);
  }
  removeManual(index: number): void {
    this.manual.update((l) => l.filter((_, i) => i !== index));
  }
  setManual(index: number, patch: Partial<TargetRow>): void {
    this.manual.update((l) =>
      l.map((t, i) => (i === index ? { ...t, ...patch } : t)),
    );
  }
  toggleRange(name: string): void {
    this.ranges.update((l) =>
      l.includes(name) ? l.filter((n) => n !== name) : [...l, name],
    );
  }
  pickAllRanges(): void {
    this.ranges.set(this.binRanges().map((b) => b.name));
  }
  toggleTechnique(name: string): void {
    this.techniques.update((l) =>
      l.includes(name) ? l.filter((n) => n !== name) : [...l, name],
    );
  }

  /** What the form still needs, in words, or "" when it can be saved. */
  missing(): string {
    if (!this.environment()) return "an environment";
    if (!this.notAfter) return "the time until which the record is valid";
    if (!this.name().trim()) return "a name";
    if (!this.owner().trim()) return "the owner of the target";
    if (this.manual().some((t) => t.address.trim() && !this.parsed(t)))
      return "a host written as host:port";
    if (!this.draftTargets().length) return "at least one host";
    return "";
  }

  save(): void {
    if (this.missing() || this.busy()) return;
    const known = new Set(this.binRanges().map((b) => b.name));
    const draft: RecordDraft = {
      name: this.name().trim(),
      owner: this.owner().trim(),
      environment: this.environment(),
      targets: this.draftTargets(),
      techniques: this.techniques(),
      test_card_ranges: this.ranges().filter((n) => known.has(n)),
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
        this.saved.emit(r);
      },
      error: (err) => {
        this.busy.set(false);
        this.formError.set(refusalText(err, "The record was not saved"));
      },
    });
  }
}
