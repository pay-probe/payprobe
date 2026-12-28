import {
  ChangeDetectionStrategy,
  Component,
  OnInit,
  computed,
  inject,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { RouterLink } from "@angular/router";
import { firstValueFrom } from "rxjs";

import { Connection } from "../connections/connection.models";
import { ConnectionsService } from "../connections/connections.service";
import { WizardProblemsComponent } from "../connections/wizard/wizard-problems.component";
import { WizardShellComponent } from "../connections/wizard/wizard-shell.component";
import { BadgeComponent } from "../shared/ui/badge.component";
import { IconComponent } from "../shared/ui/icon.component";
import { describeError } from "./service-form.component";
import {
  ConnectionChoice,
  WIZARD_STEPS,
  WizardBuild,
  WizardWrite,
  WriteResult,
  blankBuild,
  buildsProblems,
  choiceRows,
  identityFacts,
  identityProblems,
  isBlankBuild,
  nextActions,
  outcome,
  pendingWrites,
  pickedSentence,
  reviewFacts,
  roleOf,
  typeKeyOf,
  writePlan,
} from "./service-wizard.model";
import {
  BUILD_TEXT_MAX,
  LIFECYCLES,
  LIMITS,
  ServiceDraft,
  TIERS,
  blankDraft,
  bodyOf,
  label,
  lifecycleTone,
  linkProblem,
  suggestName,
  tierTone,
  typeIcon,
  typeLabel,
} from "./service.models";
import { ServicesService } from "./services.service";

/**
 * New service wizard (/services/new/wizard, ADR-0022 Decision 50).
 * 1 who the system is, 2 the connections that reach it, 3 what it calls and
 * which build runs where, 4 review and create. Nothing is written before
 * Create. Create writes the service, then the membership of each picked
 * connection, then each build; every write is listed with its result and a
 * failed one can be tried again.
 */
@Component({
  selector: "app-service-wizard",
  standalone: true,
  imports: [
    FormsModule,
    RouterLink,
    IconComponent,
    BadgeComponent,
    WizardShellComponent,
    WizardProblemsComponent,
  ],
  styleUrls: [
    "../connections/wizard/wizard.scss",
    "./service-wizard.component.scss",
  ],
  changeDetection: ChangeDetectionStrategy.Eager,
  template: `
    <pp-wizard-shell
      icon="layers"
      subtitle="Register a system you test: who it is, the connections that reach it, what it calls and which build runs where."
      backLink="/services"
      backLabel="Services"
      [steps]="stepLabels"
      [step]="step()"
      [canNext]="canNext()"
      [nextBlockedHint]="blockedHint()"
      [locked]="phase() !== 'editing'"
      (stepChange)="go($event)"
    >
      <!-- 1: identity -->
      @if (step() === 1) {
        <section class="card">
          <h3>Who is the system?</h3>
          <p class="muted">
            A service is a system your organisation owns and tests: a switch, an
            issuer host, a fraud API. The record holds no address and no secret;
            those stay on its connections.
          </p>
          <div class="grid2">
            <label class="field">
              <span>Title</span>
              <input
                type="text"
                [(ngModel)]="d.title"
                (ngModelChange)="onTitle()"
                placeholder="Card switch"
                [attr.maxlength]="limits.title"
                autocomplete="off"
              />
              <small class="muted"
                >The display name. It can change later.</small
              >
            </label>
            <label class="field">
              <span>Name</span>
              <input
                type="text"
                class="mono"
                [(ngModel)]="d.name"
                (ngModelChange)="nameTyped = true"
                placeholder="card-switch"
                maxlength="63"
                autocomplete="off"
              />
              <small class="muted"
                >The key connections refer to. Lower-case letters, digits and
                '-'.
                <strong>It cannot be changed after creation.</strong></small
              >
            </label>
            <label class="field">
              <span>Owner <small class="muted">(team)</small></span>
              <input
                type="text"
                [(ngModel)]="d.owner"
                list="wz-owners"
                placeholder="Acquiring"
                [attr.maxlength]="limits.owner"
              />
              <datalist id="wz-owners">
                @for (o of svc.list()?.owners ?? []; track o) {
                  <option [value]="o"></option>
                }
              </datalist>
              <small class="muted"
                >Information only. It restricts nothing.</small
              >
            </label>
            <label class="field">
              <span>Contact <small class="muted">(optional)</small></span>
              <input
                type="text"
                [(ngModel)]="d.contact"
                placeholder="A channel, a queue, a rota name"
                [attr.maxlength]="limits.contact"
              />
            </label>
          </div>

          <h4>How much does it matter?</h4>
          <div class="choices choices--3">
            @for (t of tiers; track t.value) {
              <button
                type="button"
                class="choice choice--small"
                [class.choice--on]="d.tier === t.value"
                [attr.aria-pressed]="d.tier === t.value"
                (click)="d.tier = t.value"
              >
                <span class="choice__head">{{ t.label }} tier</span>
                <span class="muted">{{ t.hint }}</span>
              </button>
            }
          </div>

          <h4>Where is it in its life?</h4>
          <div class="choices choices--4">
            @for (l of lifecycles; track l.value) {
              <button
                type="button"
                class="choice choice--small"
                [class.choice--on]="d.lifecycle === l.value"
                [attr.aria-pressed]="d.lifecycle === l.value"
                (click)="d.lifecycle = l.value"
              >
                <span class="choice__head">{{ l.label }}</span>
                <span class="muted">{{ l.hint }}</span>
              </button>
            }
          </div>

          <label class="field">
            <span
              >Description
              <small class="muted"
                >(optional, {{ d.description.length }} /
                {{ limits.description }})</small
              ></span
            >
            <textarea
              rows="3"
              class="prose"
              [(ngModel)]="d.description"
              placeholder="What the system does and what breaks when it is down"
              [attr.maxlength]="limits.description"
            ></textarea>
          </label>
          <pp-wizard-problems [problems]="identityProblems()" />
        </section>

        <details class="card" [open]="moreOpen()">
          <summary (click)="$event.preventDefault(); moreOpen.set(!moreOpen())">
            Tags and links
            <small class="muted">{{ moreSummary() }}</small>
          </summary>
          <label class="field">
            <span
              >Tags
              <small class="muted"
                >(comma separated, {{ limits.tags }} at most)</small
              ></span
            >
            <input
              type="text"
              [(ngModel)]="d.tags"
              placeholder="iso8583, core"
            />
            <small class="muted">The list filters by a tag.</small>
          </label>
          <div class="field">
            <span
              >Links
              <small class="muted">repository, runbook, dashboard</small></span
            >
            @for (l of d.links; track $index) {
              <div class="linkrow">
                <input
                  type="text"
                  [(ngModel)]="l.label"
                  placeholder="Runbook"
                  maxlength="80"
                  aria-label="Link label"
                />
                <input
                  type="text"
                  [(ngModel)]="l.url"
                  placeholder="https://wiki.example/runbooks/switch"
                  maxlength="500"
                  aria-label="Link URL"
                />
                <button
                  type="button"
                  class="iconbtn"
                  title="Remove link"
                  (click)="d.links.splice($index, 1)"
                >
                  <pp-icon name="x" [size]="14" />
                </button>
              </div>
              @if (linkProblem(l); as p) {
                <small class="bad">{{ p }}</small>
              }
            }
            @if (d.links.length < limits.links) {
              <button
                type="button"
                class="linkbtn"
                (click)="d.links.push({ label: '', url: '' })"
              >
                + Add a link
              </button>
            }
            <small class="muted"
              >http and https only, without a user or password in the
              URL.</small
            >
          </div>
        </details>
      }

      <!-- 2: interfaces -->
      @if (step() === 2) {
        <section class="card">
          <h3>Which connections reach it?</h3>
          <p class="muted">
            A connection names one service. An outbound connection is an
            <strong>interface</strong>: PayProbe calls the service. An inbound
            connection is a <strong>stand-in</strong>: PayProbe listens in its
            place. This step may stay empty.
          </p>
          @if (conns.connections().length) {
            <div class="row">
              <input
                type="search"
                class="search"
                placeholder="Filter connections…"
                aria-label="Filter connections"
                [ngModel]="query()"
                (ngModelChange)="query.set($event)"
              />
              <label class="check">
                <input
                  type="checkbox"
                  [ngModel]="onlyUnassigned()"
                  (ngModelChange)="onlyUnassigned.set($event)"
                />
                Only connections with no service
              </label>
              <span class="spacer"></span>
              <span class="muted"
                >{{ rows().length }} of {{ conns.connections().length }}</span
              >
            </div>
            <div class="picks" role="group" aria-label="Connections">
              @for (c of rows(); track c.name) {
                <label class="pick" [class.pick--on]="isPicked(c.name)">
                  <input
                    type="checkbox"
                    [checked]="isPicked(c.name)"
                    (change)="toggle(c.name)"
                  />
                  <pp-icon [name]="icon(c)" [size]="16" />
                  <span class="pick__main">
                    <strong>{{ c.name }}</strong>
                    <small class="muted">
                      {{ typeLabelOf(c) }}
                      @if (c.description) {
                        · {{ c.description }}
                      }
                    </small>
                  </span>
                  @if (c.disabled) {
                    <pp-badge tone="neutral">disabled</pp-badge>
                  }
                  <pp-badge
                    [tone]="role(c) === 'interface' ? 'brand' : 'info'"
                    >{{
                      role(c) === "interface" ? "Interface" : "Stand-in"
                    }}</pp-badge
                  >
                  @if (c.service) {
                    <pp-badge
                      [tone]="isPicked(c.name) ? 'warning' : 'neutral'"
                      [title]="
                        isPicked(c.name)
                          ? 'Create moves it out of ' + c.service
                          : 'It belongs to ' + c.service + ' now'
                      "
                      >{{
                        isPicked(c.name)
                          ? "moves from " + c.service
                          : "in " + c.service
                      }}</pp-badge
                    >
                  }
                </label>
              } @empty {
                <p class="muted empty">
                  @if (onlyUnassigned() && !query()) {
                    Every connection belongs to a service already. Untick the
                    filter to move one here.
                  } @else {
                    Nothing matches the filter.
                  }
                </p>
              }
            </div>
            <p class="sum">
              <pp-icon name="plug" [size]="14" /> {{ pickedSentence() }}
            </p>
          } @else if (conns.loading()) {
            <p class="muted">Loading the connections…</p>
          } @else {
            <p class="muted empty">
              No connection is registered yet. Create the service now and its
              connections afterwards: every connection wizard has a Service
              field, and the last screen here opens it for you.
            </p>
          }
        </section>
      }

      <!-- 3: dependencies and builds -->
      @if (step() === 3) {
        <section class="card">
          <h3>What does it call?</h3>
          <p class="muted">
            The registered services this one depends on. When one of them
            changes, "Run with dependents" on its page runs the scenarios of
            this service too. This step may stay empty.
          </p>
          @if (others().length) {
            @if (others().length > 8) {
              <input
                type="search"
                class="search"
                placeholder="Filter services…"
                aria-label="Filter services"
                [ngModel]="depQuery()"
                (ngModelChange)="depQuery.set($event)"
              />
            }
            <div class="picks" role="group" aria-label="Depends on">
              @for (s of shownOthers(); track s.name) {
                <label class="pick" [class.pick--on]="dependsOn(s.name)">
                  <input
                    type="checkbox"
                    [checked]="dependsOn(s.name)"
                    (change)="toggleDependency(s.name)"
                  />
                  <pp-icon name="layers" [size]="16" />
                  <span class="pick__main">
                    <strong>{{ s.title || s.name }}</strong>
                    <small class="muted"
                      >{{ s.name }}
                      @if (s.owner) {
                        · {{ s.owner }}
                      }
                    </small>
                  </span>
                  <pp-badge [tone]="tierTone(s.tier)"
                    >{{ label(tiers, s.tier) }} tier</pp-badge
                  >
                  @if (s.lifecycle !== "active") {
                    <pp-badge [tone]="lifecycleTone(s.lifecycle)">{{
                      label(lifecycles, s.lifecycle)
                    }}</pp-badge>
                  }
                </label>
              } @empty {
                <p class="muted empty">Nothing matches the filter.</p>
              }
            </div>
            <p class="sum">
              <pp-icon name="branch" [size]="14" />
              {{
                d.dependsOn.length
                  ? "Depends on " + d.dependsOn.join(", ") + "."
                  : "It depends on no registered service."
              }}
            </p>
          } @else {
            <p class="muted empty">
              No other service is registered yet. Add the dependency later, on
              the service page.
            </p>
          }
        </section>

        <section class="card">
          <h3>Which build is deployed?</h3>
          <p class="muted">
            Optional. Declare the build of this service that runs in an
            environment: a run started afterwards is stamped with it, a sign-off
            of that run names it, and the page says when a newer build has not
            been run yet. Nothing verifies the value against the running system.
          </p>
          @if (envError(); as e) {
            <p class="bad">{{ e }}</p>
          } @else if (envs()?.length === 0) {
            <p class="muted empty">
              No environment is registered, and a build is declared for a
              registered environment. Declare it later, on the service page.
            </p>
          } @else {
            @for (b of builds; track $index) {
              <div class="buildrow">
                <label class="field">
                  <span>Environment</span>
                  <select [(ngModel)]="b.environment">
                    <option value="">
                      {{ envs() === null ? "Loading…" : "Environment…" }}
                    </option>
                    @for (e of envs() ?? []; track e) {
                      <option [value]="e">{{ e }}</option>
                    }
                  </select>
                </label>
                <label class="field">
                  <span>Version</span>
                  <input
                    type="text"
                    [(ngModel)]="b.version"
                    placeholder="4.2.0, a tag or a commit"
                    [attr.maxlength]="buildMax"
                  />
                </label>
                <label class="field">
                  <span>Source <small class="muted">(optional)</small></span>
                  <input
                    type="text"
                    [(ngModel)]="b.source"
                    placeholder="pipeline 811, a commit URL"
                    [attr.maxlength]="buildMax"
                  />
                </label>
                <button
                  type="button"
                  class="iconbtn"
                  title="Remove this build"
                  (click)="builds.splice($index, 1)"
                >
                  <pp-icon name="x" [size]="14" />
                </button>
              </div>
            }
            @if (builds.length < (envs()?.length ?? 0)) {
              <button
                type="button"
                class="linkbtn"
                (click)="builds.push(blankBuild())"
              >
                + Add a build
              </button>
            }
          }
          <pp-wizard-problems [problems]="buildsProblems()" />
        </section>
      }

      <!-- 4: review, create, result -->
      @if (step() === 4) {
        @if (phase() === "editing") {
          <section class="card">
            <h3>Review</h3>
            <dl class="facts">
              @for (f of facts(); track f.k) {
                <div>
                  <dt>{{ f.k }}</dt>
                  <dd>{{ f.v }}</dd>
                </div>
              }
            </dl>
            @if (d.description.trim()) {
              <p class="desc">{{ d.description.trim() }}</p>
            }
          </section>
        }

        <section class="card">
          <h3>
            @switch (phase()) {
              @case ("editing") {
                What Create writes
              }
              @case ("writing") {
                Creating…
              }
              @default {
                {{ resultTitle() }}
              }
            }
          </h3>
          @if (phase() === "editing") {
            <p class="muted">
              In this order. The service is written first because a connection
              can only name a service that exists. Nothing is rolled back when a
              later write fails: the list says what was done, and the rest can
              be tried again.
            </p>
          }
          <ol class="plan">
            @for (w of plan(); track w.id) {
              <li [attr.data-state]="stateOf(w)">
                <span class="plan__dot">
                  @switch (stateOf(w)) {
                    @case ("done") {
                      <pp-icon name="check" [size]="12" />
                    }
                    @case ("failed") {
                      <pp-icon name="x" [size]="12" />
                    }
                    @case ("running") {
                      <pp-icon name="rotate-cw" [size]="12" />
                    }
                    @default {
                      {{ $index + 1 }}
                    }
                  }
                </span>
                <span class="plan__main">
                  {{ w.label }}
                  @if (results()[w.id]?.error; as err) {
                    <small class="bad">Not done. {{ err }}</small>
                  }
                  @if (stateOf(w) === "skipped") {
                    <small class="muted"
                      >Not tried: the service was not created.</small
                    >
                  }
                </span>
              </li>
            }
          </ol>

          @if (phase() === "editing") {
            <div class="row">
              <button
                type="button"
                class="btn btn--primary"
                [disabled]="!!createBlocker()"
                [title]="createBlocker()"
                (click)="create()"
              >
                <pp-icon name="check" [size]="14" /> Create the service
              </button>
              <span class="muted">{{
                createBlocker() ||
                  plan().length + (plan().length === 1 ? " write." : " writes.")
              }}</span>
            </div>
          }
          @if (phase() === "result" && result().failed.length) {
            <div class="result result--bad" role="alert">
              <span>
                {{ result().done }} of {{ plan().length }} writes are done.
                @if (result().created) {
                  The service exists. {{ result().failed.length }}
                  {{ result().failed.length === 1 ? "write" : "writes" }} failed
                  and nothing was rolled back.
                } @else {
                  The service was not created, so nothing else was tried.
                }
              </span>
              <span class="spacer"></span>
              @if (!result().created) {
                <button type="button" class="btn btn--sm" (click)="back()">
                  Back to the steps
                </button>
              }
              <button
                type="button"
                class="btn btn--primary btn--sm"
                (click)="create()"
              >
                Try the rest again
              </button>
            </div>
          }
          @if (phase() === "result" && !result().failed.length) {
            <div class="result result--ok" role="status">
              <pp-icon name="check-circle" [size]="16" />
              <span
                >All {{ plan().length }} writes are done.
                <strong>{{ d.title.trim() || d.name }}</strong> is
                registered.</span
              >
            </div>
          }
        </section>

        @if (phase() === "result" && result().created) {
          <section class="card">
            <h3>What next</h3>
            <div class="choices">
              @for (a of next(); track a.title) {
                <a
                  class="choice"
                  [routerLink]="a.link"
                  [queryParams]="a.query ?? {}"
                >
                  <span class="choice__head"
                    ><pp-icon [name]="a.icon" [size]="16" /> {{ a.title }}</span
                  >
                  <span class="muted">{{ a.hint }}</span>
                </a>
              }
            </div>
          </section>
        }
      }
    </pp-wizard-shell>
  `,
})
export class ServiceWizardComponent implements OnInit {
  readonly svc = inject(ServicesService);
  readonly conns = inject(ConnectionsService);

  readonly stepLabels = [...WIZARD_STEPS];
  readonly tiers = TIERS;
  readonly lifecycles = LIFECYCLES;
  readonly limits = LIMITS;
  readonly buildMax = BUILD_TEXT_MAX;
  readonly linkProblem = linkProblem;
  readonly blankBuild = blankBuild;
  readonly label = label;
  readonly tierTone = tierTone;
  readonly lifecycleTone = lifecycleTone;

  readonly step = signal(1);
  /** `editing` until Create is pressed; then the steps are locked. */
  readonly phase = signal<"editing" | "writing" | "result">("editing");

  /** The record being typed. Plain object: the template binds its fields. */
  d: ServiceDraft = blankDraft();
  /** True once the user typed a name: the title stops suggesting one. */
  nameTyped = false;
  readonly moreOpen = signal(false);

  readonly picked = signal<string[]>([]);
  readonly query = signal("");
  readonly onlyUnassigned = signal(true);

  readonly depQuery = signal("");
  builds: WizardBuild[] = [];
  /** The registry's environment names; null until it answered. */
  readonly envs = signal<string[] | null>(null);
  readonly envError = signal("");

  readonly results = signal<Record<string, WriteResult>>({});
  /** The plan frozen when Create was pressed, so a retry keeps its rows. */
  private readonly frozenPlan = signal<WizardWrite[] | null>(null);
  /** The connections as they were when Create was pressed. */
  private frozenConnections: Connection[] = [];
  /** The connections read at the start of one pass of writes. */
  private freshConnections: Connection[] | null = null;

  readonly rows = computed(() =>
    choiceRows(
      this.conns.connections(),
      this.picked(),
      this.query(),
      this.onlyUnassigned(),
    ),
  );
  readonly others = computed(() => this.svc.services());
  readonly shownOthers = computed(() => {
    const words = this.depQuery().toLowerCase().split(/\s+/).filter(Boolean);
    return this.others().filter((s) =>
      words.every((w) =>
        [s.name, s.title, s.owner].join(" ").toLowerCase().includes(w),
      ),
    );
  });

  ngOnInit(): void {
    this.svc.reload();
    this.conns.reload();
    this.svc.registryEnvironments().subscribe({
      next: (names) => this.envs.set(names),
      error: (e) => {
        this.envs.set([]);
        this.envError.set(
          e?.status === 0
            ? "The scenario service did not answer, so the environments are not listed. Declare the build later, on the service page."
            : `The environments could not be read (HTTP ${e?.status ?? "?"}). Declare the build later, on the service page.`,
        );
      },
    });
  }

  // -- step 1 ----------------------------------------------------------------

  onTitle(): void {
    if (!this.nameTyped) this.d.name = suggestName(this.d.title);
  }
  identityProblems(): string[] {
    return identityProblems(this.d, this.svc.names());
  }
  moreSummary(): string {
    const facts = identityFacts(this.d);
    const tags = facts.find((f) => f.k === "Tags")?.v;
    const links = facts.find((f) => f.k === "Links")?.v;
    return `(optional) tags: ${tags} · links: ${links}`;
  }

  // -- step 2 ----------------------------------------------------------------

  isPicked(name: string): boolean {
    return this.picked().includes(name);
  }
  toggle(name: string): void {
    this.picked.update((p) =>
      p.includes(name) ? p.filter((n) => n !== name) : [...p, name],
    );
  }
  role(c: ConnectionChoice): "interface" | "stand_in" {
    return roleOf(c);
  }
  icon(c: ConnectionChoice): string {
    return typeIcon(typeKeyOf(c));
  }
  typeLabelOf(c: ConnectionChoice): string {
    return typeLabel(typeKeyOf(c));
  }
  pickedSentence(): string {
    return pickedSentence(this.conns.connections(), this.picked());
  }

  // -- step 3 ----------------------------------------------------------------

  dependsOn(name: string): boolean {
    return this.d.dependsOn.includes(name);
  }
  toggleDependency(name: string): void {
    this.d.dependsOn = this.dependsOn(name)
      ? this.d.dependsOn.filter((n) => n !== name)
      : [...this.d.dependsOn, name];
  }
  buildsProblems(): string[] {
    return buildsProblems(this.builds, this.envs());
  }

  // -- the gates -------------------------------------------------------------

  canNext(): boolean {
    switch (this.step()) {
      case 1:
        return this.identityProblems().length === 0;
      case 2:
        return true;
      case 3:
        return (
          this.buildsProblems().length === 0 &&
          this.d.dependsOn.length <= this.limits.dependsOn
        );
      default:
        return false;
    }
  }
  blockedHint(): string {
    return "Fix what the step lists first.";
  }
  go(n: number): void {
    if (this.phase() !== "editing") return;
    if (n < this.step() || (n === this.step() + 1 && this.canNext()))
      this.step.set(n);
  }

  // -- step 4 ----------------------------------------------------------------

  facts(): { k: string; v: string }[] {
    return reviewFacts(this.d);
  }
  plan(): WizardWrite[] {
    return (
      this.frozenPlan() ??
      writePlan(this.d, this.conns.connections(), this.picked(), this.builds)
    );
  }
  stateOf(w: WizardWrite): string {
    return this.results()[w.id]?.state ?? "waiting";
  }
  result(): { created: boolean; failed: WizardWrite[]; done: number } {
    return outcome(this.plan(), this.results());
  }
  resultTitle(): string {
    const r = this.result();
    if (!r.created) return "Not created";
    return r.failed.length ? "Created, with writes that failed" : "Created";
  }
  /** Why Create is off, or "". The earlier steps are checked again: the
   *  registry may have changed while the wizard was open. */
  createBlocker(): string {
    return this.identityProblems()[0] ?? this.buildsProblems()[0] ?? "";
  }
  next() {
    const done = this.plan()
      .filter((w) => w.kind === "member" && this.stateOf(w) === "done")
      .map((w) => w.target);
    return nextActions(this.d.name, this.frozenConnections, done);
  }

  /** Leave the result of a create that wrote nothing, to fix the steps. */
  back(): void {
    this.results.set({});
    this.frozenPlan.set(null);
    this.phase.set("editing");
    this.step.set(1);
  }

  /** Run the writes that are not done yet, in order. The first run freezes
   *  the plan; a retry runs what failed or was skipped. */
  async create(): Promise<void> {
    if (this.phase() === "writing") return;
    if (this.phase() === "editing") {
      if (this.createBlocker()) return;
      this.frozenConnections = [...this.conns.connections()];
      this.frozenPlan.set(this.plan());
    }
    const name = this.d.name;
    this.freshConnections = null;
    this.phase.set("writing");
    const set = (id: string, r: WriteResult) =>
      this.results.update((all) => ({ ...all, [id]: r }));
    let created = this.results()["service"]?.state === "done";
    for (const w of pendingWrites(this.plan(), this.results())) {
      if (w.kind !== "service" && !created) {
        set(w.id, { state: "skipped" });
        continue;
      }
      set(w.id, { state: "running" });
      try {
        await this.write(w, name);
        set(w.id, { state: "done" });
        if (w.kind === "service") created = true;
      } catch (e) {
        set(w.id, { state: "failed", error: this.why(e) });
      }
    }
    this.svc.reload();
    this.conns.reload();
    this.phase.set("result");
  }

  private async write(w: WizardWrite, name: string): Promise<void> {
    if (w.kind === "service") {
      await firstValueFrom(this.svc.create(name, bodyOf(this.d)));
      return;
    }
    if (w.kind === "member") {
      // read the connections now: a save sends the whole document, and the
      // copy this page loaded would undo what somebody changed since
      const now = (this.freshConnections ??= await firstValueFrom(
        this.conns.fresh(),
      ));
      const conn = now.find((c) => c.name === w.target);
      if (!conn)
        throw new Error(`connection ${w.target} is not registered any more`);
      await firstValueFrom(this.conns.save({ ...conn, service: name }));
      return;
    }
    const b = this.builds.find(
      (x) => !isBlankBuild(x) && x.environment === w.target,
    );
    if (!b) throw new Error("the build row is gone");
    await firstValueFrom(
      this.svc.setBuild(name, b.environment, {
        version: b.version.trim(),
        source: b.source.trim(),
      }),
    );
  }

  private why(e: unknown): string {
    if (e instanceof Error && !("status" in e)) return e.message;
    const status = (e as { status?: number })?.status;
    if (status === 0) return "The scenario service did not answer.";
    return describeError(e, `The registry refused it (HTTP ${status ?? "?"}).`);
  }
}
