import {
  ChangeDetectionStrategy,
  Component,
  HostListener,
  OnInit,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
  untracked,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { RouterLink } from "@angular/router";

import {
  DEFAULT_PROJECT_ID,
  OPERATORS,
  Operator,
  Scenario,
} from "../constructor/scenario.models";
import { PlaygroundSample } from "../playground/playground-api.service";
import { EnvironmentInfo } from "../run-monitor/run.models";
import { ActiveEnvironmentService } from "../shared/active-environment.service";
import { CodeEditorComponent } from "../shared/code-editor.component";
import { UiService } from "../shared/ui.service";
import { BadgeComponent } from "../shared/ui/badge.component";
import { ButtonComponent } from "../shared/ui/button.component";
import { IconComponent } from "../shared/ui/icon.component";
import { RequestAnswerComponent } from "./request-answer.component";
import {
  ConnectionAction,
  ConnectionActions,
  NAME_MAX,
  RequestCheck,
  RequestDraft,
  RequestField,
  SendAnswer,
  actionGroups,
  blankRequest,
  changedFields,
  draftOf,
  expectedText,
  fallbackTarget,
  findAction,
  isRequest,
  isUnary,
  parseExpected,
  payloadSkeleton,
  requestProblems,
  scenarioOf,
  sendBlocker,
  snapshot,
} from "./request.models";
import { RequestsService } from "./requests.service";
import { describeError } from "./service-form.component";
import { ServiceInterface, typeLabel } from "./service.models";
import { SERVICES_STYLES } from "./services.styles";

/**
 * One request of a service (ADR-0022 phase 3): a connection, a picked
 * action, a payload and the checks on the answer. It is stored as a scenario
 * of one step, so everything a scenario has (versions, export, the scenario
 * editor) applies to it. Send runs it now under a named environment and
 * keeps no run record.
 */
@Component({
  selector: "app-request-editor",
  standalone: true,
  imports: [
    FormsModule,
    RouterLink,
    BadgeComponent,
    ButtonComponent,
    IconComponent,
    CodeEditorComponent,
    RequestAnswerComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="rq">
      <div class="rq__top">
        <button
          class="linkbtn"
          (click)="closed.emit()"
          title="Back to the service"
        >
          <pp-icon name="arrow-left" [size]="13" /> {{ serviceLabel() }}
        </button>
        <span class="spacer"></span>
        @if (base(); as b) {
          <pp-badge tone="neutral" title="The saved version of this request"
            >v{{ b.version }}</pp-badge
          >
        } @else if (!loading() && !loadError()) {
          <pp-badge tone="info">new, not saved</pp-badge>
        }
        @if (dirty()) {
          <span class="unsaved">unsaved changes</span>
        }
      </div>

      @if (loadError(); as err) {
        <p class="empty" role="alert">
          {{ err }}
          @if (notARequest(); as id) {
            <a class="link" [routerLink]="['/constructor', id]"
              >Open it in the scenario editor</a
            >.
          }
        </p>
      } @else if (loading()) {
        <p class="muted">Loading…</p>
      } @else {
        @let d = draft();
        <label class="fld block" [class.fld--changed]="changed('name')">
          <span>Name</span>
          <input
            type="text"
            class="rq__name"
            [ngModel]="d.name"
            (ngModelChange)="patch({ name: $event })"
            placeholder="Authorise 10.00 on a valid card"
            [attr.maxlength]="nameMax"
          />
        </label>

        <div class="grid2">
          <label class="fld" [class.fld--changed]="changed('connection')">
            <span>Connection</span>
            <select
              [ngModel]="d.connection"
              (ngModelChange)="pickConnection($event)"
            >
              @if (!d.connection) {
                <option value="">
                  {{
                    base()
                      ? "No pick: the default connection of the step type"
                      : "Pick a connection…"
                  }}
                </option>
              }
              @for (i of interfaces(); track i.connection) {
                <option [value]="i.connection">
                  {{ i.connection }} · {{ typeLabel(i.type)
                  }}{{ i.role === "stand_in" ? " · listens" : ""
                  }}{{ i.disabled ? " · disabled" : "" }}
                </option>
              }
              @if (foreignPick(); as f) {
                <option [value]="f">{{ f }} · not of this service</option>
              }
            </select>
            <small>
              @if (pickNote(); as note) {
                {{ note }}
              } @else {
                Where the request goes. The address comes from the environment
                you send or run against.
              }
            </small>
          </label>

          <label
            class="fld"
            [class.fld--changed]="changed('action') || changed('target')"
          >
            <span>Action</span>
            @if (offered().length) {
              <select
                [ngModel]="actionKey()"
                (ngModelChange)="pickAction($event)"
              >
                @if (!picked()) {
                  <option value="">
                    {{
                      d.action
                        ? d.action + " · not offered by this connection"
                        : "Pick an action…"
                    }}
                  </option>
                }
                @for (g of groups(); track g.label) {
                  <optgroup [label]="g.label">
                    @for (a of g.actions; track a.target + a.name) {
                      <option [value]="a.target + '::' + a.name">
                        {{ a.name
                        }}{{
                          a.label && a.label !== a.name ? " · " + a.label : ""
                        }}
                      </option>
                    }
                  </optgroup>
                }
              </select>
              <small>
                @if (picked(); as a) {
                  @if (a.operation) {
                    In the contract: <code>{{ a.operation }}</code
                    >{{ a.summary ? " · " + a.summary : "" }}
                  } @else {
                    {{
                      a.source === "connection"
                        ? "Named by the connection itself."
                        : "From the step catalog: " +
                          (a.group || a.target) +
                          "."
                    }}
                  }
                } @else {
                  Picked from what this connection offers, never typed.
                }
              </small>
            } @else {
              <input
                type="text"
                [ngModel]="d.action"
                (ngModelChange)="typeAction($event)"
                [disabled]="!d.connection && !base()"
                placeholder="the action, as the adapter names it"
              />
              <small>
                @if (actionsError(); as ae) {
                  {{ ae }}
                } @else if (actions()) {
                  The step catalog lists no action for this connection type, so
                  the action is typed.
                } @else {
                  Pick the connection first.
                }
              </small>
            }
          </label>
        </div>

        <div class="fld block" [class.fld--changed]="changed('payload')">
          <span class="rq__row">
            Payload
            <span class="spacer"></span>
            @if (picked(); as a) {
              <button
                class="linkbtn"
                (click)="insertFields(a)"
                [title]="
                  a.sample
                    ? 'Replace the payload with the sample of this operation in the contract'
                    : 'Replace the payload with the fields this action declares'
                "
              >
                {{
                  a.sample ? "Insert the contract's sample" : "Insert fields"
                }}
              </button>
            }
            @if (samples().length) {
              <select
                class="rq__mini"
                aria-label="Insert a sample"
                [ngModel]="''"
                (ngModelChange)="insertSample($event)"
              >
                <option value="">Insert sample…</option>
                @for (s of samples(); track $index) {
                  <option [value]="$index" [title]="s.notes ?? ''">
                    {{ s.name }}
                  </option>
                }
              </select>
            }
          </span>
          <app-code-editor
            language="json"
            [height]="220"
            [title]="(d.name || 'request') + ' · payload'"
            [value]="d.payload"
            (valueChange)="patch({ payload: $event })"
          />
          <small>
            A JSON object. A variable is written
            <code>{{ varHint }}</code
            >: its value is filled in when the request is sent or run. Keep
            credentials on the connection and secret values in secret variables,
            not here.
            @if (hintKeys().length) {
              This action reads: {{ hintKeys().join(", ") }}.
            }
          </small>
        </div>

        <div class="fld block" [class.fld--changed]="changed('checks')">
          <span class="rq__row">
            Checks on the answer
            <span class="sec__n">{{ d.checks.length }}</span>
            <span class="spacer"></span>
            <button class="linkbtn" (click)="addCheck()">Add a check</button>
          </span>
          @for (c of d.checks; track $index; let i = $index) {
            <div class="check">
              <input
                type="text"
                aria-label="Response field"
                placeholder="response field, e.g. response_code"
                [attr.list]="'rq-fields'"
                [ngModel]="c.field"
                (ngModelChange)="patchCheck(i, { field: $event })"
              />
              <select
                aria-label="Operator"
                [ngModel]="c.operator"
                (ngModelChange)="setOperator(i, $event)"
              >
                @for (op of operators; track op) {
                  <option [value]="op">{{ op }}</option>
                }
              </select>
              @if (!unary(c.operator)) {
                <input
                  type="text"
                  aria-label="Expected value"
                  placeholder="expected"
                  [ngModel]="text(c.expected)"
                  (ngModelChange)="patchCheck(i, { expected: parse($event) })"
                />
              } @else {
                <span class="muted check__none">no value</span>
              }
              <button
                class="iconbtn"
                title="Remove this check"
                (click)="removeCheck(i)"
              >
                <pp-icon name="x" [size]="13" />
              </button>
            </div>
          } @empty {
            <small
              >No check yet. Without one, any reply that is not an error
              passes.</small
            >
          }
          <datalist id="rq-fields">
            @for (f of picked()?.response_fields ?? []; track f) {
              <option [value]="f"></option>
            }
          </datalist>
        </div>

        <details class="rq__more" [open]="!!d.description">
          <summary>Description</summary>
          <label
            class="fld block"
            [class.fld--changed]="changed('description')"
          >
            <textarea
              aria-label="Description"
              [ngModel]="d.description"
              (ngModelChange)="patch({ description: $event })"
              placeholder="What this request proves, and what a good answer is."
            ></textarea>
          </label>
        </details>

        @if (problems().length && dirty()) {
          <ul class="problems">
            @for (p of problems(); track p) {
              <li>{{ p }}</li>
            }
          </ul>
        }
        @if (saveProblem(); as sp) {
          <p class="problems problems--flat" role="alert">
            Not saved. {{ sp }}
          </p>
        }

        <div class="actions">
          <pp-button
            variant="primary"
            icon="check"
            [disabled]="!!problems().length || saving() || !dirty()"
            [title]="
              problems()[0] ||
              (dirty() ? 'Save the request' : 'Nothing to save')
            "
            (click)="save()"
            >{{
              saving() ? "Saving…" : base() ? "Save" : "Save request"
            }}</pp-button
          >
          @if (base(); as b) {
            <pp-button
              variant="ghost"
              icon="copy"
              [disabled]="dirty()"
              [title]="
                dirty()
                  ? 'Save or discard the changes first'
                  : 'Copy this request'
              "
              (click)="duplicate(b)"
              >Duplicate</pp-button
            >
            <a
              class="link rq__open"
              [routerLink]="['/constructor', b.id]"
              title="A request is a scenario of one step: versions, variables, export and more steps live in the scenario editor"
              ><pp-icon name="flow" [size]="13" /> Open in the scenario
              editor</a
            >
            <span class="spacer"></span>
            <pp-button
              variant="ghost"
              icon="x"
              title="Delete this request. It is a scenario: deleting it removes it everywhere."
              (click)="remove(b)"
              >Delete</pp-button
            >
          } @else {
            <span class="spacer"></span>
            <pp-button variant="ghost" (click)="closed.emit()"
              >Cancel</pp-button
            >
          }
        </div>

        <div class="send">
          <div class="send__bar">
            <pp-icon name="send" [size]="16" />
            <strong>Send now</strong>
            <select
              aria-label="Environment to send against"
              [ngModel]="env()"
              (ngModelChange)="pickEnv($event)"
              [disabled]="sending() || !envs()?.length"
            >
              <option value="">
                {{ envs() === null ? "Loading…" : "Environment…" }}
              </option>
              @for (e of envs() ?? []; track e.name) {
                <option [value]="e.name" [title]="e.description">
                  {{
                    e.label && e.label !== e.name
                      ? e.label + " (" + e.name + ")"
                      : e.name
                  }}{{ e.mode === "mock" ? " · mock" : "" }}
                </option>
              }
            </select>
            <pp-button
              variant="secondary"
              size="sm"
              icon="send"
              [disabled]="!!sendBlock() || sending()"
              [title]="sendBlock() || sendHint()"
              (click)="send()"
              >{{
                sending() ? "Sending…" : env() ? "Send to " + env() : "Send"
              }}</pp-button
            >
          </div>
          <p class="muted send__hint">
            @if (envError(); as ee) {
              {{ ee }}
            } @else if (envMode() === "mock") {
              {{ env() }} is a mock environment: the mock adapter answers and
              nothing is dialled.
            } @else if (env()) {
              Sends this one request, as it is on the screen, to the address
              {{ env() }} holds for the connection. It keeps no run record and
              does not change the last result of the service. Use Run on the
              service for that.
            } @else {
              Sends this one request, as it is on the screen, saved or not.
            }
          </p>
          @if (sendProblem(); as p) {
            <p class="problems problems--flat" role="alert">
              Not sent. {{ p }}
            </p>
          }
          <app-request-answer [answer]="answer()" [stale]="answerStale()" />
        </div>
      }
    </div>
  `,
  styles: [
    SERVICES_STYLES,
    `
      .grid2 {
        grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
      }
      .fld {
        min-width: 0;
      }
      .fld select,
      .fld input {
        min-width: 0;
        max-width: 100%;
      }
      .rq__top {
        display: flex;
        align-items: center;
        gap: 8px;
        margin-bottom: 0.8rem;
        font-size: 0.82rem;
      }
      .rq__top .linkbtn {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        text-decoration: none;
      }
      .block {
        margin-bottom: 0.8rem;
      }
      .rq__name {
        font-size: 1rem !important;
        font-weight: 600;
      }
      .rq__row {
        display: flex;
        align-items: center;
        gap: 8px;
      }
      .rq__mini,
      .send select {
        padding: 0.25rem 0.45rem;
        border: 1px solid var(--color-border);
        border-radius: 8px;
        background: var(--color-bg);
        color: var(--color-text);
        font: inherit;
        font-size: 0.78rem;
        max-width: 220px;
      }
      .check {
        display: grid;
        grid-template-columns: minmax(0, 1.3fr) 110px minmax(0, 1fr) 26px;
        gap: 6px;
        align-items: center;
      }
      .check__none {
        font-size: 0.76rem;
      }
      .rq__more {
        margin-bottom: 0.8rem;
        font-size: 0.8rem;
      }
      .rq__more summary {
        cursor: pointer;
        color: var(--color-muted);
        margin-bottom: 6px;
      }
      .rq__open {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        font-size: 0.8rem;
      }
      .problems--flat {
        padding-left: 0.8rem;
        margin-top: 0.6rem;
      }
      .actions {
        flex-wrap: wrap;
      }
      .send {
        margin-top: 1.1rem;
        padding-top: 0.9rem;
        border-top: 1px solid var(--color-border);
      }
      .send__bar {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
        font-size: 0.85rem;
      }
      .send__hint {
        margin: 0.45rem 0 0;
        font-size: 0.76rem;
        line-height: 1.45;
      }
      @media (max-width: 720px) {
        .grid2 {
          grid-template-columns: minmax(0, 1fr);
        }
        .check {
          grid-template-columns: 1fr 1fr;
        }
      }
    `,
  ],
})
export class RequestEditorComponent implements OnInit {
  private readonly api = inject(RequestsService);
  private readonly ui = inject(UiService);
  private readonly active = inject(ActiveEnvironmentService);

  /** The service's display name, for the way back. */
  readonly serviceLabel = input.required<string>();
  /** The connections of the service: what a request can pick. */
  readonly interfaces = input<ServiceInterface[]>([]);
  /** The stored request to open, or null for a new one. */
  readonly requestId = input<string | null>(null);
  /** For a new request: the connection it starts on. */
  readonly connection = input("");

  /** A request was created, saved, duplicated: its scenario id. */
  readonly saved = output<string>();
  readonly removed = output<void>();
  readonly closed = output<void>();

  readonly operators = OPERATORS;
  readonly nameMax = NAME_MAX;
  readonly typeLabel = typeLabel;
  /** Written here because the template would read `${` as its own syntax. */
  readonly varHint = "${vars.NAME}";

  readonly loading = signal(false);
  readonly loadError = signal("");
  /** Set when the id names a scenario of several steps: its id. */
  readonly notARequest = signal("");
  readonly base = signal<Scenario | null>(null);
  readonly draft = signal<RequestDraft>(blankRequest(""));
  private readonly savedDraft = signal<RequestDraft>(blankRequest(""));

  readonly actions = signal<ConnectionActions | null>(null);
  readonly actionsError = signal("");
  readonly samples = signal<PlaygroundSample[]>([]);

  readonly envs = signal<EnvironmentInfo[] | null>(null);
  readonly envError = signal("");
  readonly env = signal("");

  readonly saving = signal(false);
  readonly saveProblem = signal("");
  readonly sending = signal(false);
  readonly sendProblem = signal("");
  readonly answer = signal<SendAnswer | null>(null);
  /** The draft the last answer was for. */
  private readonly answeredFor = signal("");

  readonly offered = computed<ConnectionAction[]>(
    () => this.actions()?.actions ?? [],
  );
  readonly groups = computed(() => actionGroups(this.offered()));
  readonly picked = computed(() => {
    const d = this.draft();
    return d.action ? findAction(this.offered(), d.target, d.action) : null;
  });
  readonly actionKey = computed(() => {
    const a = this.picked();
    return a ? `${a.target}::${a.name}` : "";
  });
  readonly hintKeys = computed(() => {
    const a = this.picked();
    if (!a) return [];
    const params = (a.params ?? []).map((p) => p.name);
    return params.length ? params : Object.keys(a.payload_hint ?? {});
  });

  readonly dirty = computed(
    () => snapshot(this.draft()) !== snapshot(this.savedDraft()),
  );
  private readonly changedSet = computed(() =>
    this.base()
      ? changedFields(this.draft(), this.savedDraft())
      : new Set<RequestField>(),
  );
  readonly problems = computed(() => {
    const d = this.draft();
    const out = requestProblems(d, this.actions() ? this.offered() : null);
    if (!d.connection && !this.base())
      out.unshift("Pick the connection the request goes to.");
    return out;
  });

  /** A pick that is not a connection of this service: a group, or a
   *  connection of another service. Kept selectable so it is not lost. */
  readonly foreignPick = computed(() => {
    const pick = this.draft().connection;
    return pick && !this.interfaces().some((i) => i.connection === pick)
      ? pick
      : "";
  });
  readonly pickNote = computed(() => {
    const pick = this.draft().connection;
    const own = this.interfaces().find((i) => i.connection === pick);
    if (own?.role === "stand_in")
      return "This connection listens: PayProbe stands in for the service on it. A request dials its port, which only answers while a listener runs.";
    if (own?.disabled)
      return "This connection is disabled. A direct pick still dials it.";
    if (this.foreignPick())
      return "A group or a connection of another service. The request is listed here because it reaches a connection of this service.";
    return "";
  });

  readonly envMode = computed(
    () => (this.envs() ?? []).find((e) => e.name === this.env())?.mode ?? "",
  );
  readonly sendBlock = computed(
    () =>
      this.envError() || sendBlocker(this.problems(), this.envs(), this.env()),
  );
  readonly sendHint = computed(() =>
    this.envMode() === "mock"
      ? `Answered by the mock adapter of ${this.env()}. Nothing is dialled.`
      : `Send this request to the address ${this.env()} holds. No run record is kept.`,
  );
  readonly answerStale = computed(
    () => !!this.answer() && this.answeredFor() !== snapshot(this.draft()),
  );

  constructor() {
    // open what the inputs name: a stored request, or a new one
    effect(() => {
      const id = this.requestId();
      const connection = this.connection();
      untracked(() => this.open(id, connection));
    });
    // the actions and samples follow the picked connection (a computed, so
    // typing in another field does not read them again)
    const pick = computed(() => this.draft().connection);
    effect(() => {
      const name = pick();
      untracked(() => this.loadActions(name));
    });
  }

  ngOnInit(): void {
    this.api.environments().subscribe({
      next: (list) => {
        this.envs.set(list ?? []);
        const current = this.active.active();
        if (current && (list ?? []).some((e) => e.name === current))
          this.env.set(current);
      },
      error: (e) => {
        this.envs.set([]);
        this.envError.set(
          e?.status === 0
            ? "The orchestrator did not answer, so nothing can be sent from here. Saving still works."
            : `The orchestrator did not list its environments (HTTP ${e?.status ?? "?"}).`,
        );
      },
    });
  }

  /** True while the form holds changes that are not saved. */
  isDirty(): boolean {
    return !this.loadError() && this.dirty();
  }

  @HostListener("window:beforeunload", ["$event"])
  beforeUnload(event: BeforeUnloadEvent): void {
    if (this.isDirty()) event.preventDefault();
  }

  changed(field: RequestField): boolean {
    return this.changedSet().has(field);
  }

  // ---- load -----------------------------------------------------------------
  private open(id: string | null, connection: string): void {
    this.answer.set(null);
    this.sendProblem.set("");
    this.saveProblem.set("");
    this.loadError.set("");
    this.notARequest.set("");
    if (!id) {
      this.base.set(null);
      this.loading.set(false);
      const fresh = blankRequest(connection);
      this.savedDraft.set(fresh);
      this.draft.set({ ...fresh });
      return;
    }
    if (this.base()?.id === id) return; // just saved: already on the screen
    this.loading.set(true);
    this.api.get(id).subscribe({
      next: (sc) => {
        if (this.requestId() !== id) return; // a newer selection won
        this.loading.set(false);
        if (!isRequest(sc)) {
          this.notARequest.set(sc.id);
          this.loadError.set(
            `"${sc.name}" has ${sc.steps.length} steps, so it is a scenario, not a single request.`,
          );
          return;
        }
        this.adopt(sc);
      },
      error: (e) => {
        if (this.requestId() !== id) return;
        this.loading.set(false);
        this.loadError.set(
          e?.status === 404
            ? "This request does not exist any more."
            : e?.status === 0
              ? "The scenario service did not answer."
              : `The request could not be read (HTTP ${e?.status ?? "?"}).`,
        );
      },
    });
  }

  /** Make a stored scenario the baseline of the form. */
  private adopt(sc: Scenario): void {
    this.base.set(sc);
    this.savedDraft.set(draftOf(sc));
    this.draft.set(draftOf(sc));
  }

  private loadActions(pick: string): void {
    this.actions.set(null);
    this.actionsError.set("");
    this.samples.set([]);
    if (!pick) return;
    this.api.actions(pick).subscribe({
      next: (a) => {
        if (this.draft().connection !== pick) return;
        this.actions.set(a);
      },
      error: (e) => {
        if (this.draft().connection !== pick) return;
        this.actionsError.set(
          e?.status === 404
            ? "The registry lists no actions for this pick (a group, or an older registry), so the action is typed."
            : "The actions of the connection could not be read, so the action is typed.",
        );
      },
    });
    this.api.samples(pick).subscribe({
      next: (s) => {
        if (this.draft().connection === pick) this.samples.set(s);
      },
      error: () => undefined, // samples are a convenience
    });
  }

  // ---- edit -----------------------------------------------------------------
  patch(change: Partial<RequestDraft>): void {
    this.draft.update((d) => ({ ...d, ...change }));
    this.saveProblem.set("");
  }

  pickConnection(name: string): void {
    // the actions of another connection type differ: the action is picked again
    const old = this.interfaces().find(
      (i) => i.connection === this.draft().connection,
    );
    const next = this.interfaces().find((i) => i.connection === name);
    const sameType = !!old && !!next && old.type === next.type;
    this.patch(
      sameType
        ? { connection: name }
        : { connection: name, action: "", target: "" },
    );
  }

  pickAction(key: string): void {
    const [target, name] = key.split("::");
    const action = findAction(this.offered(), target, name);
    if (!action) return;
    const empty = ["", "{}"].includes(this.draft().payload.replace(/\s+/g, ""));
    this.patch({
      target: action.target,
      action: action.name,
      ...(empty ? { payload: payloadSkeleton(action) } : {}),
    });
  }

  typeAction(name: string): void {
    const d = this.draft();
    this.patch({
      action: name,
      target: d.target || fallbackTarget(this.actions()?.type ?? ""),
    });
  }

  insertFields(action: ConnectionAction): void {
    this.patch({ payload: payloadSkeleton(action) });
  }

  insertSample(index: string): void {
    const sample = this.samples()[Number(index)];
    if (!sample) return;
    const offered = findAction(
      this.offered(),
      this.draft().target,
      sample.action,
    );
    this.patch({
      payload: JSON.stringify(sample.payload ?? {}, null, 2),
      ...(offered
        ? { action: offered.name, target: offered.target }
        : this.offered().length
          ? {}
          : {
              action: sample.action,
              target:
                this.draft().target ||
                fallbackTarget(this.actions()?.type ?? ""),
            }),
      ...(this.draft().name.trim() ? {} : { name: sample.name }),
    });
  }

  addCheck(): void {
    this.patch({
      checks: [
        ...this.draft().checks,
        { field: "", operator: "eq", expected: "" },
      ],
    });
  }
  removeCheck(index: number): void {
    this.patch({
      checks: this.draft().checks.filter((_, i) => i !== index),
    });
  }
  patchCheck(index: number, change: Partial<RequestCheck>): void {
    this.patch({
      checks: this.draft().checks.map((c, i) =>
        i === index ? { ...c, ...change } : c,
      ),
    });
  }
  setOperator(index: number, op: string): void {
    this.patchCheck(
      index,
      isUnary(op)
        ? { operator: op as Operator, expected: undefined }
        : { operator: op as Operator },
    );
  }
  unary(op: string): boolean {
    return isUnary(op);
  }
  text(value: unknown): string {
    return expectedText(value);
  }
  parse(raw: string): unknown {
    return parseExpected(raw);
  }

  // ---- save, duplicate, delete -------------------------------------------------
  save(): void {
    if (this.problems().length || this.saving()) return;
    const base = this.base();
    const doc = scenarioOf(this.draft(), base);
    this.saving.set(true);
    this.saveProblem.set("");
    const call = base
      ? this.api.update(base.id, doc, base.version)
      : this.api.create(doc);
    call.subscribe({
      next: (sc) => {
        this.saving.set(false);
        // keep the text as the user formatted it; only the baseline moves
        this.base.set(sc);
        this.savedDraft.set({ ...this.draft() });
        this.ui.toast("success", `Saved "${sc.name}" as v${sc.version}.`);
        this.saved.emit(sc.id);
      },
      error: (e) => {
        this.saving.set(false);
        this.saveProblem.set(
          e?.status === 409
            ? "Someone saved this request after you opened it. Your text is still here: copy what you need, then open the request again to get their version."
            : e?.status === 0
              ? "The scenario service did not answer."
              : describeError(
                  e,
                  `The scenario service refused it (HTTP ${e?.status ?? "?"}).`,
                ),
        );
      },
    });
  }

  duplicate(base: Scenario): void {
    this.api.duplicate(base.id).subscribe({
      next: (copy) => {
        this.ui.toast("success", `Copied as "${copy.name}".`);
        this.saved.emit(copy.id);
      },
      error: (e) =>
        this.ui.toast("error", describeError(e, "The request was not copied.")),
    });
  }

  async remove(base: Scenario): Promise<void> {
    const ok = await this.ui.confirm(
      `Delete the request "${base.name}"? It is a scenario: it is removed from every set and from the runs of this service.`,
      { confirmLabel: "Delete", danger: true },
    );
    if (!ok) return;
    this.api.remove(base.id).subscribe({
      next: () => {
        this.ui.toast("success", `Deleted "${base.name}".`);
        // nothing left to lose: the form must not ask about unsaved changes
        this.savedDraft.set({ ...this.draft() });
        this.removed.emit();
      },
      error: (e) =>
        this.ui.toast(
          "error",
          describeError(e, "The request was not deleted."),
        ),
    });
  }

  // ---- send -------------------------------------------------------------------
  pickEnv(name: string): void {
    this.env.set(name);
    this.sendProblem.set("");
  }

  send(): void {
    if (this.sendBlock() || this.sending()) return;
    const base = this.base();
    const draft = this.draft();
    const doc = scenarioOf(draft, base);
    const body = base
      ? { ...doc, id: base.id, project_id: base.project_id }
      : { ...doc, project_id: DEFAULT_PROJECT_ID };
    const sentFor = snapshot(draft);
    this.sending.set(true);
    this.sendProblem.set("");
    this.api.send(body, doc.steps[0].id, this.env()).subscribe({
      next: (a) => {
        this.sending.set(false);
        this.answer.set(a);
        this.answeredFor.set(sentFor);
      },
      error: (e) => {
        this.sending.set(false);
        this.sendProblem.set(
          e?.status === 0
            ? "The orchestrator did not answer."
            : e?.status === 404 && e?.error?.detail === "Not Found"
              ? "This orchestrator is older than the page: it has no Send. Run the service instead."
              : describeError(
                  e,
                  `The orchestrator refused it (HTTP ${e?.status ?? "?"}).`,
                ),
        );
      },
    });
  }
}
