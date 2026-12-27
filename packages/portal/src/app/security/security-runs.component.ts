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
import { UiService } from "../shared/ui.service";
import { IconComponent } from "../shared/ui/icon.component";
import { SecurityApiService } from "./security-api.service";
import {
  AuthRecord,
  ScenarioInfo,
  SecurityRun,
  SecurityState,
  ago,
  refusalText,
  runMeta,
  tabLink,
  when,
} from "./security.model";
import { SECURITY_STYLES } from "./security.styles";

/**
 * Runs: start a check under an approved record and watch recent security runs.
 * The Start form offers only approved, in-window records and the saved
 * scenarios; the server still checks everything (a stopped module, a lapsed
 * record, a step kind outside the fence) and answers in its own words.
 */
@Component({
  selector: "app-security-runs",
  standalone: true,
  imports: [FormsModule, RouterLink, IconComponent, AgChipComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="start">
      <h3>Start a security run</h3>
      @if (stopped) {
        <p class="note note--bad">
          <pp-icon name="stop" [size]="14" />
          <span
            >Security runs are stopped. A person with the security role resumes
            them on any tab before a new run can start.</span
          >
        </p>
      } @else if (!canStart) {
        <p class="note">
          <pp-icon name="lock" [size]="14" />
          <span
            >Starting a run needs the <code>admin</code> or
            <code>operator</code> role (the record's creator may start).</span
          >
        </p>
      } @else if (!approved().length) {
        <p class="note">
          <pp-icon name="info" [size]="14" />
          <span
            >No approved authorisation record yet. Create one and have a second
            person approve it on the
            <a [routerLink]="recordsLink">Authorisations</a> tab.</span
          >
        </p>
      } @else {
        <div class="form">
          <label>
            Authorisation record
            <select [(ngModel)]="recordId">
              <option value="" disabled>Choose a record…</option>
              @for (r of approved(); track r.id) {
                <option [value]="r.id">
                  {{ r.name }} — {{ r.environment }} ({{ r.targets.length }}
                  {{ r.targets.length === 1 ? "target" : "targets" }})
                </option>
              }
            </select>
          </label>

          @if (chosen(); as r) {
            <div class="chosen">
              <div>
                <span class="k">Environment</span
                ><span>{{ r.environment }}</span>
              </div>
              <div>
                <span class="k">Targets</span>
                <span class="mono">{{ targetList(r) }}</span>
              </div>
              <div>
                <span class="k">Techniques</span>
                <span>{{
                  r.techniques.length ? r.techniques.join(", ") : "none listed"
                }}</span>
              </div>
              <div>
                <span class="k">Valid until</span>
                <span [title]="date(r.not_after)">{{ r.not_after }}</span>
              </div>
            </div>
          }

          <label>
            Scenarios to run
            @if (scenarios() === null) {
              <span class="sub">Loading saved scenarios…</span>
            } @else if (!scenarios()!.length) {
              <span class="sub"
                >No saved scenarios. Author one (see
                <code>examples/security/</code>) and save it first.</span
              >
            } @else {
              <div class="checks">
                @for (s of scenarios()!; track s.id) {
                  <label class="check">
                    <input
                      type="checkbox"
                      [checked]="picked().has(s.id)"
                      (change)="pick(s.id)"
                    />
                    <span>
                      <span class="name">{{ s.name || s.id }}</span>
                      @if (s.description) {
                        <span class="sub">{{ s.description }}</span>
                      }
                    </span>
                  </label>
                }
              </div>
            }
          </label>

          <div class="ops">
            <button
              class="btn btn--primary"
              [disabled]="busy() || !recordId || !picked().size"
              (click)="start()"
            >
              <pp-icon name="play" [size]="14" /> Start the run
            </button>
            <span class="sub"
              >The run connects only to the record's frozen targets, stops on a
              card outside its test ranges, and keeps no frame bytes.</span
            >
          </div>
        </div>
      }
    </section>

    <section>
      <h3>Recent security runs</h3>
      @if (runs().length) {
        <div class="grid">
          <table>
            <thead>
              <tr>
                <th>Status</th>
                <th>Environment</th>
                <th>Started</th>
                <th>Ended</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              @for (r of runs(); track r.id) {
                <tr>
                  <td>
                    <app-ag-chip
                      [tone]="run(r.status).tone"
                      [icon]="run(r.status).icon"
                      [hint]="run(r.status).hint"
                      [pulse]="r.status === 'running'"
                      >{{ run(r.status).label }}</app-ag-chip
                    >
                    @if (r.stop_reason) {
                      <span class="sub">{{ r.stop_reason }}</span>
                    }
                  </td>
                  <td>
                    {{ r.environment }}
                    <span class="sub mono">{{ r.id }}</span>
                  </td>
                  <td [title]="date(r.started_at)">
                    {{ r.started_by }}, {{ rel(r.started_at) }}
                  </td>
                  <td>
                    @if (r.ended_at) {
                      <span [title]="date(r.ended_at)">{{
                        rel(r.ended_at)
                      }}</span>
                    } @else {
                      <span class="muted">—</span>
                    }
                  </td>
                  <td class="ops">
                    @if (r.status === "running") {
                      <button
                        class="btn btn--sm"
                        [disabled]="busy()"
                        (click)="stop(r)"
                      >
                        <pp-icon name="stop" [size]="12" /> Stop
                      </button>
                    }
                    <a
                      class="btn btn--sm"
                      [routerLink]="['/run-monitor']"
                      [queryParams]="{ run: r.id }"
                      >Open</a
                    >
                  </td>
                </tr>
              }
            </tbody>
          </table>
        </div>
        <p class="note">
          <pp-icon name="info" [size]="14" />
          <span
            >A run's verdict becomes a finding on the
            <a [routerLink]="findingsLink">Findings</a> tab. A run is an
            ordinary platform run too: <strong>Open</strong> shows its steps and
            trace (already redacted).</span
          >
        </p>
      } @else {
        <div class="empty">
          <strong>No security runs yet.</strong>
          Start one above. A run executes a saved scenario inside the signed
          scope of its record.
        </div>
      }
    </section>
  `,
  styles: [
    SECURITY_STYLES,
    `
      :host {
        display: flex;
        flex-direction: column;
        gap: 18px;
      }
      h3 {
        margin: 0 0 8px;
        font-size: 14px;
      }
      .start {
        border: 1px solid var(--border);
        border-radius: var(--radius-lg, 10px);
        padding: 14px 16px;
        background: var(--bg-surface);
      }
      .form {
        display: flex;
        flex-direction: column;
        gap: 12px;
        max-width: 640px;
      }
      .form > label {
        display: flex;
        flex-direction: column;
        gap: 4px;
        font-size: 12px;
        color: var(--text-secondary);
      }
      select {
        font: inherit;
        padding: 7px 8px;
        border: 1px solid var(--border);
        border-radius: 6px;
        background: var(--bg-surface);
        color: var(--text-primary);
      }
      .chosen {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 6px 24px;
        padding: 10px 12px;
        border-radius: 8px;
        background: color-mix(in srgb, var(--brand) 5%, transparent);
        font-size: 13px;
      }
      .chosen .k {
        display: block;
        font-size: 11px;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        color: var(--text-muted);
      }
      .checks {
        display: flex;
        flex-direction: column;
        gap: 6px;
        max-height: 220px;
        overflow: auto;
        border: 1px solid var(--border);
        border-radius: 8px;
        padding: 8px;
      }
      .check {
        display: grid;
        grid-template-columns: max-content 1fr;
        gap: 8px;
        align-items: start;
        font-size: 13px;
        color: var(--text-primary);
      }
      .ops {
        display: flex;
        align-items: center;
        gap: 10px;
        flex-wrap: wrap;
      }
      .btn--sm {
        padding: 3px 8px;
        font-size: 12px;
      }
      @media (max-width: 720px) {
        .chosen {
          grid-template-columns: 1fr;
        }
      }
    `,
  ],
})
export class SecurityRunsComponent {
  private readonly api = inject(SecurityApiService);
  private readonly ui = inject(UiService);

  /** The records the page already loaded; the form offers the approved ones. */
  @Input() records: AuthRecord[] = [];
  @Input() state: SecurityState | null = null;
  @Input() canStart = false;
  @Input() now = Date.now();
  @Input() set beat(_: number) {
    this.refresh();
  }
  /** Ask the page to reload (a run changed the records' "last run"). */
  @Output() changed = new EventEmitter<void>();

  readonly runs = signal<SecurityRun[]>([]);
  readonly scenarios = signal<ScenarioInfo[] | null>(null);
  readonly picked = signal<Set<string>>(new Set());
  readonly busy = signal(false);
  recordId = "";

  readonly recordsLink = tabLink("authorisations");
  readonly findingsLink = tabLink("findings");

  get stopped(): boolean {
    return !!this.state?.stopped;
  }

  readonly approved = computed(() =>
    this.records.filter((r) => r.state === "approved"),
  );

  readonly chosen = computed(() =>
    this.approved().find((r) => r.id === this.recordId),
  );

  private loadedScenarios = false;

  run(status: string) {
    return runMeta(status);
  }
  rel(iso: string | null | undefined): string {
    return ago(iso, this.now);
  }
  date(iso: string | null | undefined): string {
    return when(iso);
  }
  targetList(r: AuthRecord): string {
    return r.targets.map((t) => `${t.scheme}://${t.host}:${t.port}`).join(", ");
  }

  pick(id: string): void {
    this.picked.update((s) => {
      const next = new Set(s);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });
  }

  start(): void {
    const ids = [...this.picked()];
    if (!this.recordId || !ids.length) return;
    this.busy.set(true);
    this.api.startRun(this.recordId, ids).subscribe({
      next: (res) => {
        this.busy.set(false);
        this.picked.set(new Set());
        this.ui.toast("success", `Security run ${res.run_id} started.`);
        this.refresh();
        this.changed.emit();
      },
      error: (err) => {
        this.busy.set(false);
        this.ui.toast("error", refusalText(err, "The run was refused"));
      },
    });
  }

  async stop(r: SecurityRun): Promise<void> {
    const ok = await this.ui.confirm(
      `Stop security run ${r.id}? It stops after its current step.`,
      { title: "Stop this run", confirmLabel: "Stop", danger: true },
    );
    if (!ok) return;
    this.busy.set(true);
    this.api.stopRun(r.id).subscribe({
      next: () => {
        this.busy.set(false);
        this.ui.toast("success", "The run was stopped.");
        this.refresh();
      },
      error: (err) => {
        this.busy.set(false);
        this.ui.toast("error", refusalText(err, "Stop was refused"));
      },
    });
  }

  private refresh(): void {
    this.api.runs().subscribe({
      next: (rows) => this.runs.set(rows),
      error: () => {
        /* the page's state poll reports the orchestrator being down */
      },
    });
    if (!this.loadedScenarios) {
      this.loadedScenarios = true;
      this.api.scenarios().subscribe({
        next: (list) => this.scenarios.set(list ?? []),
        error: () => this.scenarios.set([]),
      });
    }
  }
}
