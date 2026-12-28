import {
  ChangeDetectionStrategy,
  Component,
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

import { UiService } from "../shared/ui.service";
import { BadgeComponent } from "../shared/ui/badge.component";
import { ButtonComponent } from "../shared/ui/button.component";
import { IconComponent } from "../shared/ui/icon.component";
import { describeError } from "./service-form.component";
import {
  BUILD_TEXT_MAX,
  BuildRow,
  ServiceBuild,
  ServiceStatusRow,
  ago,
  buildProblems,
  buildRows,
  buildStateLabel,
  buildStateTone,
  verdictIcon,
  verdictTone,
} from "./service.models";
import { ServicesService } from "./services.service";
import { SERVICES_STYLES } from "./services.styles";

/**
 * The builds of one service (ADR-0022 Decisions 42, 43, 48): per
 * environment, the build someone declared is deployed there, beside the
 * build the last run judged. The two differ after a deploy and before the
 * next run: that environment is marked "Not tested yet".
 *
 * A build is declared here by a person, or by the service's deploy pipeline
 * with the call shown under "From a pipeline". Nothing verifies the value
 * against the running system.
 */
@Component({
  selector: "app-service-builds",
  standalone: true,
  imports: [
    FormsModule,
    RouterLink,
    BadgeComponent,
    ButtonComponent,
    IconComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="sec">
      <div class="sec__head sec__head--wrap">
        <pp-icon name="package" [size]="16" /> Builds
        <span class="sec__n">{{ declaredCount() }}</span>
        @if (untested(); as n) {
          <span
            class="chip chip--warn"
            title="A build is declared there and the last run judged another build, or no run reached the service"
            >{{ n }} not tested yet</span
          >
        }
        <span class="spacer"></span>
        @if (!unsupported() && !editing()) {
          <button class="linkbtn" (click)="startNew()">Declare a build</button>
        }
      </div>

      @if (unsupported()) {
        <p class="empty">
          This registry is older than the page: it keeps no builds. Upgrade
          scenario-service to declare which build is deployed in an environment.
        </p>
      } @else {
        @if (rows().length) {
          <div class="tbl" role="table" aria-label="Builds per environment">
            <div class="tr tr--head" role="row">
              <span role="columnheader">Environment</span>
              <span role="columnheader">Declared build</span>
              <span role="columnheader">Last run judged</span>
              <span role="columnheader">State</span>
              <span role="columnheader" class="tr__act"></span>
            </div>
            @for (r of rows(); track r.environment) {
              <div
                class="tr"
                role="row"
                [class.tr--warn]="r.state === 'untested' && r.declared"
              >
                <span role="cell">
                  <strong>{{ r.environment }}</strong>
                  @if (r.stale) {
                    <em
                      class="stale"
                      title="No environment of this name is registered any more. The build can only be cleared."
                      >not registered</em
                    >
                  }
                </span>
                <span role="cell">
                  @if (r.declared; as b) {
                    <code [title]="b.version">{{ b.version }}</code>
                    @if (b.source) {
                      <small class="muted src" [title]="b.source">{{
                        b.source
                      }}</small>
                    }
                    <small class="muted"
                      >by {{ b.set_by || "unknown" }}
                      @if (ago(b.set_at)) {
                        · {{ ago(b.set_at) }}
                      }
                    </small>
                  } @else {
                    <span class="muted">none declared</span>
                  }
                </span>
                <span role="cell">
                  @if (r.row; as s) {
                    <a
                      class="verdict"
                      [attr.data-tone]="tone(s.verdict)"
                      [routerLink]="['/reports', s.run_id]"
                      title="Open the run report"
                    >
                      <pp-icon [name]="icon(s.verdict)" [size]="12" />
                      {{ s.verdict }}</a
                    >
                    @if (s.build) {
                      <code>{{ s.build }}</code>
                    } @else if (s.build === null) {
                      <small class="muted">no build</small>
                    }
                    @if (ago(s.finished_at)) {
                      <small class="muted">{{ ago(s.finished_at) }}</small>
                    }
                  } @else {
                    <span class="muted">no run yet</span>
                  }
                </span>
                <span role="cell">
                  <pp-badge
                    [tone]="stateTone(r.state)"
                    [title]="stateHint(r)"
                    >{{ stateLabel(r.state, !!r.row) }}</pp-badge
                  >
                </span>
                <span role="cell" class="tr__act">
                  @if (!r.stale) {
                    <button
                      class="iconbtn"
                      [title]="
                        r.declared
                          ? 'Declare another build for ' + r.environment
                          : 'Declare the build deployed in ' + r.environment
                      "
                      [disabled]="busy()"
                      (click)="edit(r)"
                    >
                      <pp-icon name="pencil" [size]="14" />
                    </button>
                  }
                  @if (r.declared) {
                    <button
                      class="iconbtn"
                      [title]="'Clear the build declared for ' + r.environment"
                      [disabled]="busy()"
                      (click)="clear(r)"
                    >
                      <pp-icon name="x" [size]="14" />
                    </button>
                  }
                </span>
              </div>
            }
          </div>
        } @else if (!editing()) {
          <p class="empty">
            No build is declared. Declare which build of this service is
            deployed in an environment: a run started afterwards is stamped with
            it, a sign-off of that run names it, and this page says when a newer
            build has not been run yet.
          </p>
        }

        @if (editing()) {
          <div class="form" role="group" aria-label="Declare a build">
            <label class="fld">
              <span>Environment</span>
              <select
                [ngModel]="env()"
                (ngModelChange)="env.set($event)"
                [disabled]="busy() || locked()"
              >
                <option value="">
                  {{ envs() === null ? "Loading…" : "Environment…" }}
                </option>
                @for (e of envs() ?? []; track e) {
                  <option [value]="e">{{ e }}</option>
                }
              </select>
              @if (envError(); as e) {
                <small class="bad">{{ e }}</small>
              } @else if (envs()?.length === 0) {
                <small
                  >No environment is registered. A build is declared for a
                  registered environment; create one under Environments.</small
                >
              } @else {
                <small>A registered environment.</small>
              }
            </label>
            <label class="fld">
              <span>Version</span>
              <input
                type="text"
                [ngModel]="version()"
                (ngModelChange)="version.set($event)"
                placeholder="4.2.0, a tag or a commit"
                [attr.maxlength]="max"
                [disabled]="busy()"
              />
              <small>What names the build for its owner.</small>
            </label>
            <label class="fld fld--wide">
              <span>Source <small>(optional)</small></span>
              <input
                type="text"
                [ngModel]="source()"
                (ngModelChange)="source.set($event)"
                placeholder="pipeline 811, a commit URL, a note"
                [attr.maxlength]="max"
                [disabled]="busy()"
              />
              <small>Where the value comes from. No credential.</small>
            </label>
            <div class="form__foot">
              @if (touched() && problems().length) {
                <span class="bad" role="alert">{{ problems()[0] }}</span>
              } @else {
                <span class="muted"
                  >Declared by you, verified by nothing. Runs that already
                  started keep the build they were stamped with.</span
                >
              }
              <span class="spacer"></span>
              <pp-button variant="ghost" size="sm" (click)="cancel()"
                >Cancel</pp-button
              >
              <pp-button
                variant="primary"
                size="sm"
                icon="check"
                [disabled]="busy() || !env()"
                (click)="save()"
                >{{ busy() ? "Saving…" : "Declare" }}</pp-button
              >
            </div>
          </div>
        }

        <button
          class="linkbtn pipe__toggle"
          (click)="pipeOpen.set(!pipeOpen())"
        >
          {{ pipeOpen() ? "Hide" : "From a pipeline" }}
        </button>
        @if (pipeOpen()) {
          <div class="pipe">
            <p class="muted">
              The deploy pipeline of the service declares the build after it
              deployed, with a token of its own. The same version and source
              again changes nothing.
            </p>
            <pre>{{ pipeCall() }}</pre>
          </div>
        }
      }
    </div>
  `,
  styles: [
    SERVICES_STYLES,
    `
      .sec__head--wrap {
        flex-wrap: wrap;
      }
      .tbl {
        border: 1px solid var(--color-border);
        border-radius: 10px;
        overflow: hidden;
        font-size: 0.82rem;
      }
      .tr {
        display: grid;
        grid-template-columns:
          minmax(90px, 1fr) minmax(150px, 2fr) minmax(150px, 1.6fr)
          minmax(96px, auto) 64px;
        gap: 10px;
        align-items: center;
        padding: 0.5rem 0.75rem;
        border-top: 1px solid var(--color-border);
        border-left: 3px solid transparent;
      }
      .tr:first-child {
        border-top: none;
      }
      .tr--head {
        background: var(--color-bg-soft, var(--color-node));
        color: var(--color-muted);
        font-size: 0.72rem;
        text-transform: uppercase;
        letter-spacing: 0.03em;
      }
      .tr--warn {
        border-left-color: var(--color-warning, #c78a2d);
      }
      .tr > span {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
        min-width: 0;
      }
      .tr code {
        max-width: 100%;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .src {
        max-width: 100%;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .tr__act {
        justify-content: flex-end;
      }
      .stale {
        font-style: normal;
        font-size: 0.7rem;
        color: var(--color-warning, #c78a2d);
        border: 1px dashed currentColor;
        border-radius: 999px;
        padding: 0 6px;
      }
      .verdict {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        text-decoration: none;
        color: var(--color-muted);
      }
      .verdict[data-tone="success"] {
        color: var(--color-success, #0c9b6f);
      }
      .verdict[data-tone="warning"] {
        color: var(--color-warning, #b4690e);
      }
      .verdict[data-tone="danger"] {
        color: var(--color-danger, #dc2626);
      }
      .verdict:hover {
        text-decoration: underline;
      }
      .form {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 0.7rem;
        margin-top: 0.7rem;
        padding: 0.8rem;
        border: 1px solid var(--color-border);
        border-radius: 10px;
        background: var(--color-bg-soft, transparent);
      }
      .fld--wide,
      .form__foot {
        grid-column: 1 / -1;
      }
      .form__foot {
        display: flex;
        align-items: center;
        gap: 8px;
        font-size: 0.78rem;
      }
      .bad {
        color: var(--color-danger, #dc2626);
      }
      .pipe__toggle {
        display: inline-block;
        margin-top: 0.6rem;
        font-size: 0.78rem;
      }
      .pipe {
        margin-top: 0.4rem;
        font-size: 0.8rem;
      }
      .pipe p {
        margin: 0 0 0.4rem;
      }
      pre {
        margin: 0;
        padding: 0.6rem 0.8rem;
        border: 1px solid var(--color-border);
        border-radius: 8px;
        background: var(--color-bg-soft, var(--color-node));
        font-size: 0.76rem;
        white-space: pre-wrap;
        word-break: break-all;
      }
      @media (max-width: 760px) {
        .tr {
          grid-template-columns: 1fr 1fr;
        }
        .tr--head {
          display: none;
        }
        .form {
          grid-template-columns: 1fr;
        }
      }
    `,
  ],
})
export class ServiceBuildsComponent implements OnInit {
  private readonly svc = inject(ServicesService);
  private readonly ui = inject(UiService);

  /** The service's name, as the registry stores it. */
  readonly service = input.required<string>();
  /** The record's `builds`; undefined from a registry older than builds. */
  readonly builds = input<Record<string, ServiceBuild> | undefined>(undefined);
  /** The board rows of this service, one per environment. */
  readonly status = input<readonly ServiceStatusRow[]>([]);
  /** Emitted after a build was declared or cleared. */
  readonly changed = output<void>();

  /** The registry's environment names; null until it answered. */
  readonly envs = signal<string[] | null>(null);
  readonly envError = signal("");

  readonly editing = signal(false);
  /** True while editing the build of one row: the environment is fixed. */
  readonly locked = signal(false);
  readonly env = signal("");
  readonly version = signal("");
  readonly source = signal("");
  readonly touched = signal(false);
  readonly busy = signal(false);
  readonly pipeOpen = signal(false);

  readonly max = BUILD_TEXT_MAX;
  readonly ago = ago;
  readonly tone = verdictTone;
  readonly icon = verdictIcon;
  readonly stateLabel = buildStateLabel;
  readonly stateTone = buildStateTone;

  readonly unsupported = computed(() => this.builds() === undefined);
  readonly rows = computed(() =>
    buildRows(this.builds(), this.status(), this.envs()),
  );
  readonly declaredCount = computed(
    () => Object.keys(this.builds() ?? {}).length,
  );
  readonly untested = computed(
    () =>
      this.rows().filter((r) => r.declared && r.state === "untested").length,
  );
  readonly problems = computed(() => {
    const out = buildProblems(this.version(), this.source());
    if (!this.env()) out.unshift("Pick the environment.");
    return out;
  });
  readonly pipeCall = computed(
    () =>
      `curl -X PUT "$PAYPROBE/api/scenarios/services/${this.service()}/builds/<environment>" \\\n` +
      `  -H "Authorization: Bearer $PAYPROBE_TOKEN" -H "Content-Type: application/json" \\\n` +
      `  -d '{"version": "<version>", "source": "<pipeline run>"}'`,
  );

  constructor() {
    // an open form belongs to the service it was opened for
    effect(() => {
      this.service();
      untracked(() => this.cancel());
    });
  }

  ngOnInit(): void {
    this.svc.registryEnvironments().subscribe({
      next: (names) => {
        this.envs.set(names);
        this.envError.set("");
      },
      error: (e) => {
        this.envs.set([]);
        this.envError.set(
          e?.status === 0
            ? "The scenario service did not answer, so the environments are not listed."
            : `The environments could not be read (HTTP ${e?.status ?? "?"}).`,
        );
      },
    });
  }

  stateHint(r: BuildRow): string {
    switch (r.state) {
      case "tested":
        return `The last run in ${r.environment} judged the declared build.`;
      case "untested":
        return r.row
          ? `The last run in ${r.environment} judged ${r.row.build ? "build " + r.row.build : "no declared build"}. Run the service to judge ${r.declared?.version}.`
          : `No run has reached the service in ${r.environment} since the build was declared.`;
      case "unknown":
        return "This orchestrator is older than builds: it does not say which build its run judged.";
      default:
        return `Runs in ${r.environment} are stamped without a build.`;
    }
  }

  startNew(): void {
    this.locked.set(false);
    this.env.set("");
    this.version.set("");
    this.source.set("");
    this.touched.set(false);
    this.editing.set(true);
  }

  edit(r: BuildRow): void {
    this.locked.set(true);
    this.env.set(r.environment);
    this.version.set(r.declared?.version ?? "");
    this.source.set(r.declared?.source ?? "");
    this.touched.set(false);
    this.editing.set(true);
  }

  cancel(): void {
    this.editing.set(false);
    this.touched.set(false);
  }

  save(): void {
    this.touched.set(true);
    if (this.problems().length || this.busy()) return;
    const environment = this.env();
    const body = {
      version: this.version().trim(),
      source: this.source().trim(),
    };
    this.busy.set(true);
    this.svc.setBuild(this.service(), environment, body).subscribe({
      next: () => {
        this.busy.set(false);
        this.editing.set(false);
        this.ui.toast(
          "success",
          `Build ${body.version} is declared for ${environment}. The next run there is stamped with it.`,
        );
        this.changed.emit();
      },
      error: (e) => {
        this.busy.set(false);
        this.ui.toast("error", describeError(e, `The build was not declared.`));
      },
    });
  }

  async clear(r: BuildRow): Promise<void> {
    const ok = await this.ui.confirm(
      `Clear build ${r.declared?.version} declared for ${r.environment}? ` +
        "Runs there are then stamped without a build. Runs that already finished keep theirs.",
      { title: "Clear the declared build", confirmLabel: "Clear" },
    );
    if (!ok) return;
    this.busy.set(true);
    this.svc.deleteBuild(this.service(), r.environment).subscribe({
      next: () => {
        this.busy.set(false);
        this.changed.emit();
      },
      error: (e) => {
        this.busy.set(false);
        this.ui.toast("error", describeError(e, "The build was not cleared."));
      },
    });
  }
}
