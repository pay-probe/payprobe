import {
  ChangeDetectionStrategy,
  Component,
  OnInit,
  computed,
  effect,
  inject,
  input,
  signal,
  untracked,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { Router, RouterLink } from "@angular/router";

import { RunApiService } from "../run-monitor/run-api.service";
import { EnvironmentInfo } from "../run-monitor/run.models";
import { ActiveEnvironmentService } from "../shared/active-environment.service";
import { UiService } from "../shared/ui.service";
import { ButtonComponent } from "../shared/ui/button.component";
import { describeError } from "./service-form.component";
import { runBlocker } from "./service.models";

/**
 * Run a service (ADR-0022 Decision 14): one run of every scenario that
 * covers it, against one environment. The orchestrator resolves the
 * scenarios from the registry when the run starts; this control sends the
 * service name and the environment name, nothing else.
 *
 * With `withDependents` it is "Run with dependents" (Decision 47): the same
 * request with one flag, and the orchestrator adds the scenarios of every
 * service that depends on this one.
 */
@Component({
  selector: "app-service-run",
  standalone: true,
  imports: [FormsModule, RouterLink, ButtonComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <span class="run">
      <select
        aria-label="Environment to run against"
        [ngModel]="env()"
        (ngModelChange)="pick($event)"
        [disabled]="busy() || !envs()?.length"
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
            }}
          </option>
        }
      </select>
      <pp-button
        variant="primary"
        size="sm"
        icon="play"
        [disabled]="!!blocker() || busy()"
        [title]="blocker() || hint()"
        (click)="run()"
        >{{
          busy()
            ? "Starting…"
            : withDependents()
              ? "Run with dependents (" + scenarios() + ")"
              : "Run all " + scenarios()
        }}</pp-button
      >
    </span>
    @if (problem(); as p) {
      <span class="run__problem" role="alert">Not started. {{ p }}</span>
    }
    @if (narrow(); as id) {
      <span class="run__problem" role="alert">
        Run
        <a [routerLink]="['/run-monitor', id]">{{ id.slice(0, 8) }}</a>
        started, but this orchestrator is older than "with dependents": it
        ignored the flag and runs the scenarios of this service alone. Upgrade
        the orchestrator to run the dependents too.
      </span>
    }
  `,
  styles: [
    `
      :host {
        display: inline-flex;
        flex-direction: column;
        align-items: flex-end;
        gap: 4px;
        font-weight: 400;
      }
      .run {
        display: inline-flex;
        align-items: center;
        gap: 6px;
      }
      select {
        max-width: 190px;
        padding: 0.3rem 0.5rem;
        border: 1px solid var(--color-border);
        border-radius: 8px;
        background: var(--color-bg);
        color: var(--color-text);
        font: inherit;
        font-size: 0.8rem;
      }
      .run__problem {
        max-width: 420px;
        text-align: right;
        font-size: 0.76rem;
        line-height: 1.4;
        color: var(--color-danger, #dc2626);
      }
      .run__problem a {
        color: inherit;
        font-weight: 600;
      }
    `,
  ],
})
export class ServiceRunComponent implements OnInit {
  private readonly runApi = inject(RunApiService);
  private readonly active = inject(ActiveEnvironmentService);
  private readonly router = inject(Router);
  private readonly ui = inject(UiService);

  /** The service's name, as the registry stores it. */
  readonly service = input.required<string>();
  /** What the user calls it, for the confirmation. */
  readonly label = input("");
  /** How many scenarios cover it, from the open detail. Requests are
   *  scenarios of one step and are counted in. */
  readonly scenarios = input(0);
  /** How many of them are requests, for the words on the page. */
  readonly requests = input(0);
  /** True when the orchestrator is older than run by service. Such an
   *  orchestrator drops the `service` key and runs another selection, so
   *  the control stays off. */
  readonly unsupported = input(false);
  /** "Run with dependents": `scenarios` then counts the impact view. */
  readonly withDependents = input(false);
  /** How many services depend on this one, for the words on the page. */
  readonly dependents = input(0);

  /** Environments the orchestrator can run against; null until it answers. */
  readonly envs = signal<EnvironmentInfo[] | null>(null);
  readonly env = signal("");
  readonly busy = signal(false);
  /** Why the last start was refused, in the orchestrator's words, or "". */
  readonly problem = signal("");
  /** Id of a run an older orchestrator started without the dependents. */
  readonly narrow = signal("");

  /** Why the environments could not be listed, or "". */
  readonly envError = signal("");

  readonly blocker = computed(
    () =>
      (this.unsupported()
        ? "This orchestrator is older than the page. It does not know a run by service and would run something else."
        : "") ||
      this.envError() ||
      runBlocker(this.scenarios(), this.envs(), this.env()),
  );
  /** "3 requests and 2 scenarios", as the page counts them. */
  readonly what = computed(() => {
    const requests = this.requests();
    const longer = this.scenarios() - requests;
    const parts = [];
    if (requests) parts.push(`${requests} request(s)`);
    if (longer || !requests) parts.push(`${longer} scenario(s)`);
    return parts.join(" and ");
  });
  /** "this service" or "this service and the 2 services that depend on it". */
  readonly whom = computed(() => {
    const n = this.dependents();
    return this.withDependents()
      ? `this service and the ${n} ${n === 1 ? "service that depends" : "services that depend"} on it`
      : "this service";
  });
  readonly hint = computed(
    () =>
      `Start one run of the ${this.what()} that cover ${this.whom()}, against ${this.env()}. ` +
      (this.withDependents()
        ? "The orchestrator reads the dependents again when the run starts. A result is filed for every service the run reaches."
        : "The result is filed on this page when the run finishes."),
  );

  constructor() {
    // a refusal belongs to the service it was about
    effect(() => {
      this.service();
      untracked(() => {
        this.problem.set("");
        this.narrow.set("");
      });
    });
  }

  ngOnInit(): void {
    this.runApi.environments().subscribe({
      next: (list) => {
        this.envs.set(list ?? []);
        // the environment the platform is working against, when it can be
        // run; never a silent first-of-the-list
        const current = this.active.active();
        if (current && (list ?? []).some((e) => e.name === current))
          this.env.set(current);
      },
      error: (e) => {
        this.envs.set([]);
        this.envError.set(
          e?.status === 0
            ? "The orchestrator did not answer, so a run cannot be started from here."
            : `The orchestrator did not list its environments (HTTP ${e?.status ?? "?"}).`,
        );
      },
    });
  }

  pick(name: string): void {
    this.env.set(name);
    this.problem.set("");
    this.narrow.set("");
  }

  async run(): Promise<void> {
    if (this.blocker() || this.busy()) return;
    const environment = this.env();
    const service = this.service();
    const wide = this.withDependents();
    const n = this.dependents();
    const ok = await this.ui.confirm(
      `Run the ${this.what()} that cover "${this.label() || service}"` +
        (wide
          ? ` and the ${n} ${n === 1 ? "service that depends" : "services that depend"} on it`
          : "") +
        ` against ${environment}? ` +
        "They send real traffic to the addresses this environment holds.",
      {
        title: wide ? "Run with dependents" : "Run this service",
        confirmLabel: "Run",
      },
    );
    if (!ok) return;
    this.busy.set(true);
    this.problem.set("");
    this.narrow.set("");
    const request = wide
      ? { service, environment_name: environment, with_dependents: true }
      : { service, environment_name: environment };
    this.runApi.start(request).subscribe({
      next: (res) => {
        this.busy.set(false);
        // an orchestrator older than the flag ignores it and does not echo
        // it: say what was started instead of showing a run of less
        if (wide && res.with_dependents !== true) {
          this.narrow.set(res.run_id);
          return;
        }
        this.router.navigate(["/run-monitor", res.run_id]);
      },
      error: (e) => {
        this.busy.set(false);
        this.problem.set(
          e?.status === 0
            ? "The orchestrator did not answer."
            : describeError(
                e,
                `The orchestrator refused the run (HTTP ${e?.status ?? "?"}).`,
              ),
        );
      },
    });
  }
}
