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
import { Router } from "@angular/router";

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
 */
@Component({
  selector: "app-service-run",
  standalone: true,
  imports: [FormsModule, ButtonComponent],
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
        >{{ busy() ? "Starting…" : "Run all " + scenarios() }}</pp-button
      >
    </span>
    @if (problem(); as p) {
      <span class="run__problem" role="alert">Not started. {{ p }}</span>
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

  /** Environments the orchestrator can run against; null until it answers. */
  readonly envs = signal<EnvironmentInfo[] | null>(null);
  readonly env = signal("");
  readonly busy = signal(false);
  /** Why the last start was refused, in the orchestrator's words, or "". */
  readonly problem = signal("");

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
  readonly hint = computed(
    () =>
      `Start one run of the ${this.what()} that cover this service, against ${this.env()}. ` +
      "The result is filed on this page when the run finishes.",
  );

  constructor() {
    // a refusal belongs to the service it was about
    effect(() => {
      this.service();
      untracked(() => this.problem.set(""));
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
  }

  async run(): Promise<void> {
    if (this.blocker() || this.busy()) return;
    const environment = this.env();
    const service = this.service();
    const ok = await this.ui.confirm(
      `Run the ${this.what()} that cover "${this.label() || service}" against ${environment}? ` +
        "They send real traffic to the addresses this environment holds.",
      { title: "Run this service", confirmLabel: "Run" },
    );
    if (!ok) return;
    this.busy.set(true);
    this.problem.set("");
    this.runApi.start({ service, environment_name: environment }).subscribe({
      next: (res) => {
        this.busy.set(false);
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
