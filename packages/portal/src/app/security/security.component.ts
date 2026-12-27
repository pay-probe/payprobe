import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  OnDestroy,
  OnInit,
  computed,
  inject,
  signal,
} from "@angular/core";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { ActivatedRoute, Router, RouterLink } from "@angular/router";
import { combineLatest, debounceTime } from "rxjs";

import { AuthService } from "../auth/auth.service";
import { UsersService } from "../auth/users.service";
import { PagePoll, PollHealth } from "../shared/poll-health";
import { RuntimeConfigService } from "../shared/runtime-config.service";
import { UiService } from "../shared/ui.service";
import { IconComponent } from "../shared/ui/icon.component";
import { PageHeaderComponent } from "../shared/ui/page-header.component";
import { StaleChipComponent } from "../shared/ui/stale-chip.component";
import { SecurityApiService } from "./security-api.service";
import { SecurityAuditComponent } from "./security-audit.component";
import { SecurityFindingsComponent } from "./security-findings.component";
import { SecurityGuideComponent } from "./security-guide.component";
import { SecurityOverviewComponent } from "./security-overview.component";
import { SecurityPathComponent } from "./security-path.component";
import { SecurityRunsComponent } from "./security-runs.component";
import {
  RecordsAsk,
  SecurityRecordsComponent,
} from "./security-records.component";
import {
  AuthRecord,
  Overview,
  SecurityState,
  SecurityTab,
  StepAction,
  TAB_META,
  TAB_ORDER,
  ago,
  pathSteps,
  refusalText,
  tabLink,
  tabOf,
} from "./security.model";
import { SECURITY_STYLES } from "./security.styles";

const POLL_MS = 15_000;

/**
 * Security: the menu group of the security test module (ADR-0021 phase 1,
 * the safety layer).
 *
 * Three tabs, each a deep link (`/security`, `/security/authorisations`,
 * `/security/audit`): which environments may be tested, who allowed which
 * hosts, and every act in a chain that shows a change. The page decides
 * nothing: roles, the two-person rule, the class of an environment and every
 * refusal are the server's, shown in its own words.
 *
 * One poll (PagePoll + PollHealth) feeds every tab, so an orchestrator that
 * stopped answering is never mistaken for "nothing is allowed".
 */
@Component({
  selector: "app-security",
  standalone: true,
  imports: [
    RouterLink,
    PageHeaderComponent,
    StaleChipComponent,
    IconComponent,
    SecurityOverviewComponent,
    SecurityRecordsComponent,
    SecurityRunsComponent,
    SecurityFindingsComponent,
    SecurityAuditComponent,
    SecurityGuideComponent,
    SecurityPathComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="sec">
      <pp-page-header>
        <div subtitle>
          <span class="muted"
            >Attack your own test systems, inside a signed authorisation</span
          >
          <pp-stale-chip [health]="health" />
        </div>
        @if (state(); as s) {
          @if (s.stopped) {
            <button
              class="btn btn--primary"
              [disabled]="busy() || !canResume()"
              [title]="
                canResume()
                  ? 'Let security runs start again'
                  : 'Only a person with the security role resumes'
              "
              (click)="resume()"
            >
              <pp-icon name="play" [size]="14" /> Resume security runs
            </button>
          } @else {
            <button
              class="btn btn--danger"
              [disabled]="busy()"
              title="Stop every security run now and refuse new ones. Any signed-in person may press this."
              (click)="stopAll()"
            >
              <pp-icon name="stop" [size]="14" /> Stop all
            </button>
          }
        }
      </pp-page-header>

      <div class="sec__body">
        <nav class="jobs" aria-label="Security sections">
          @for (t of tabs(); track t.key) {
            <a
              class="job"
              [class.job--on]="tab() === t.key"
              [class.job--alert]="t.alert"
              [routerLink]="t.link"
              [attr.aria-current]="tab() === t.key ? 'page' : null"
            >
              <span class="job__ico"
                ><pp-icon [name]="t.icon" [size]="18"
              /></span>
              <span class="job__txt">
                <span class="job__top">
                  <span class="job__label">{{ t.label }}</span>
                  <span class="job__num"
                    ><strong>{{ t.value }}</strong> {{ t.unit }}</span
                  >
                </span>
                <span class="job__what">{{ t.what }}</span>
                @if (t.sub) {
                  <span class="job__sub">{{ t.sub }}</span>
                }
              </span>
            </a>
          }
        </nav>

        @if (unreachable()) {
          <div class="banner banner--warn" role="status">
            <pp-icon name="alert-circle" [size]="16" />
            <div>
              <strong>The orchestrator is not answering</strong> at
              <code>{{ base() }}</code
              >. Nothing on this page is known until it does. A running security
              run keeps its own limits and its record's window.
            </div>
          </div>
        }

        @if (state(); as s) {
          @if (s.stopped; as st) {
            <div class="banner banner--bad" role="status">
              <pp-icon name="stop" [size]="16" />
              <div>
                <strong>Security runs are stopped.</strong>
                Stop all was pressed by {{ st.by }}, {{ rel(st.at) }}. Every
                security run was stopped and a new one is refused until a person
                with the security role resumes.
              </div>
              <button
                class="btn btn--primary"
                [disabled]="busy() || !canResume()"
                [title]="
                  canResume()
                    ? ''
                    : 'Only a person with the security role resumes'
                "
                (click)="resume()"
              >
                Resume
              </button>
            </div>
          }
          @if (s.untrusted) {
            <div class="banner banner--warn" role="status">
              <pp-icon name="info" [size]="16" />
              <div>
                <strong>Dev mode: identities are not trusted here</strong>
                ({{ s.untrusted }}). A person may approve their own record, so a
                record may name only this machine (127.0.0.1, localhost). Audit
                rows are marked <code>dev</code>. To test another host, run with
                real sign-in, a real <code>AUTH_JWT_SECRET</code> and a non-dev
                <code>PAYPROBE_ENV</code>.
              </div>
            </div>
          }
          @if (!s.persistent) {
            <div class="banner banner--warn" role="status">
              <pp-icon name="database" [size]="16" />
              <div>
                <strong>Records and the audit are kept in memory.</strong>
                A restart of the orchestrator loses them. Set
                <code>SECURITY_DB</code> to a file on a volume.
              </div>
            </div>
          }
        }

        @if (
          (tab() === "overview" || tab() === "authorisations") &&
          state() &&
          overview()
        ) {
          <app-security-path
            [steps]="steps()"
            [roles]="roles()"
            [username]="username()"
            [busy]="busy()"
            (act)="step($event)"
          />
        }

        @switch (tab()) {
          @case ("overview") {
            <app-security-guide topic="overview" />
            <app-security-overview [overview]="overview()" [now]="now()" />
          }
          @case ("authorisations") {
            <app-security-guide
              topic="authorisations"
              [maxDays]="state()?.ceilings?.record_max_days ?? 30"
              [maxRps]="state()?.ceilings?.max_rps ?? 50"
              [maxRequests]="state()?.ceilings?.max_requests ?? 20000"
              [maxDuration]="state()?.ceilings?.max_duration_s ?? 1800"
            />
            <app-security-records
              [recordList]="records()"
              [environments]="overview()?.environments ?? []"
              [state]="state()"
              [roles]="roles()"
              [username]="username()"
              [now]="now()"
              [stopped]="state()?.stopped ?? null"
              [approvers]="approvers()"
              [ask]="ask()"
              (asked)="ask.set(null)"
              [environmentFilter]="envFilter()"
              (pickEnv)="setEnv($event)"
              (changed)="reload()"
            />
          }
          @case ("runs") {
            <app-security-guide topic="runs" />
            <app-security-runs
              [records]="records()"
              [state]="state()"
              [canStart]="canStart()"
              [beat]="beat()"
              [now]="now()"
              (changed)="reload()"
            />
          }
          @case ("findings") {
            <app-security-guide topic="findings" />
            <app-security-findings
              [canAccept]="canResume()"
              [beat]="beat()"
              [now]="now()"
            />
          }
          @case ("audit") {
            <app-security-guide topic="audit" />
            <app-security-audit [beat]="beat()" [now]="now()" />
          }
        }
      </div>
    </div>
  `,
  styles: [
    SECURITY_STYLES,
    `
      .sec {
        display: flex;
        flex-direction: column;
      }
      .sec__body {
        display: flex;
        flex-direction: column;
        gap: 12px;
        padding: var(--space-4, 16px) var(--space-6, 24px) var(--space-6, 24px);
      }
      [subtitle] {
        display: flex;
        align-items: center;
        gap: 10px;
      }

      /* the three jobs: the page's own menu (the Agents page pattern) */
      .jobs {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
        gap: 10px;
      }
      .job {
        display: grid;
        grid-template-columns: 36px minmax(0, 1fr);
        gap: 10px;
        align-items: start;
        padding: 10px 12px;
        border: 1px solid var(--border);
        border-radius: var(--radius-lg, 10px);
        background: var(--bg-surface);
        color: var(--text-primary);
        text-decoration: none;
        transition:
          border-color 0.14s ease,
          box-shadow 0.14s ease;
      }
      .job:hover {
        border-color: color-mix(in srgb, var(--brand) 45%, var(--border));
        box-shadow: var(--shadow-sm);
      }
      .job:focus-visible {
        outline: none;
        box-shadow: var(--focus-ring, 0 0 0 3px rgba(83, 51, 237, 0.3));
      }
      .job--on {
        border-color: var(--brand);
        box-shadow: 0 0 0 1px var(--brand) inset;
        background: color-mix(in srgb, var(--brand) 6%, var(--bg-surface));
      }
      .job__ico {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 36px;
        height: 36px;
        border-radius: 10px;
        background: color-mix(in srgb, var(--brand) 13%, transparent);
        color: var(--brand);
      }
      .job--alert .job__ico {
        background: color-mix(in srgb, var(--color-warning) 18%, transparent);
        color: var(--color-warning);
      }
      .job__txt {
        display: flex;
        flex-direction: column;
        gap: 2px;
        min-width: 0;
      }
      .job__top {
        display: flex;
        align-items: baseline;
        justify-content: space-between;
        gap: 8px;
      }
      .job__label {
        font-weight: 600;
        font-size: 14px;
      }
      .job__num {
        font-size: 12px;
        color: var(--text-secondary);
        white-space: nowrap;
      }
      .job__num strong {
        font-size: 20px;
        line-height: 1;
        color: var(--text-primary);
      }
      .job__what {
        font-size: 12px;
        line-height: 1.35;
        color: var(--text-muted);
      }
      .job__sub {
        font-size: 12px;
        color: var(--text-secondary);
      }
      .job--alert .job__sub {
        color: var(--color-warning);
        font-weight: 600;
      }

      .banner {
        display: grid;
        grid-template-columns: max-content minmax(0, 1fr) max-content;
        gap: 10px;
        align-items: center;
        border-radius: var(--radius-md, 8px);
        padding: 10px 14px;
        font-size: 13px;
        line-height: 1.45;
      }
      .banner--warn {
        border: 1px solid
          color-mix(in srgb, var(--color-warning) 55%, transparent);
        background: color-mix(in srgb, var(--color-warning) 9%, transparent);
      }
      .banner--warn > pp-icon {
        color: var(--color-warning);
      }
      .banner--bad {
        border: 1px solid
          color-mix(in srgb, var(--color-danger) 60%, transparent);
        background: color-mix(in srgb, var(--color-danger) 9%, transparent);
      }
      .banner--bad > pp-icon {
        color: var(--color-danger);
      }
      @media (max-width: 900px) {
        .jobs {
          grid-template-columns: 1fr;
        }
        .banner {
          grid-template-columns: max-content minmax(0, 1fr);
        }
        .banner > .btn {
          grid-column: 1 / -1;
        }
      }
    `,
  ],
})
export class SecurityComponent implements OnInit, OnDestroy {
  private readonly api = inject(SecurityApiService);
  private readonly ui = inject(UiService);
  private readonly auth = inject(AuthService);
  private readonly users = inject(UsersService);
  private readonly cfg = inject(RuntimeConfigService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly destroyRef = inject(DestroyRef);

  readonly health = new PollHealth();
  readonly tab = signal<SecurityTab>("overview");
  readonly envFilter = signal("");
  readonly state = signal<SecurityState | null>(null);
  readonly overview = signal<Overview | null>(null);
  readonly records = signal<AuthRecord[]>([]);
  readonly auditRows = signal<number | null>(null);
  readonly unreachable = signal(false);
  readonly busy = signal(false);
  readonly now = signal(Date.now());
  /** Counts the polls; the Audit tab reads its newest rows on each one. */
  readonly beat = signal(0);

  readonly roles = computed(() => this.auth.user()?.roles ?? []);
  readonly username = computed(() => this.auth.user()?.username ?? "");
  readonly canResume = computed(() => this.roles().includes("security"));
  readonly canStart = computed(
    () =>
      this.roles().includes("admin") ||
      this.roles().includes("operator") ||
      !!this.state()?.untrusted,
  );
  readonly base = computed(() => this.cfg.runApiBase);

  /** Users who hold the security role. Null: this person may not list users. */
  readonly approvers = signal<string[] | null>(null);
  /** An ask to the records list. The list takes it once and hands it back. */
  readonly ask = signal<RecordsAsk | null>(null);

  /** The four steps to a security run, with what this person does next. */
  readonly steps = computed(() =>
    pathSteps({
      environments: this.overview()?.environments ?? [],
      records: this.records(),
      stopped: this.state()?.stopped ?? null,
      untrusted: !!this.state()?.untrusted,
      roles: this.roles(),
      username: this.username(),
      approvers: this.approvers(),
    }),
  );

  /** The three cards of the page menu, each with its headline number. */
  readonly tabs = computed(() => {
    const envs = this.overview()?.environments ?? [];
    const test = envs.filter((e) => e.classification === "test").length;
    const running = this.overview()?.running ?? 0;
    const records = this.records();
    const valid = records.filter((r) => r.state === "approved").length;
    const drafts = records.filter((r) => r.state === "draft").length;
    const rows = this.auditRows();
    const openFindings = envs.reduce((n, e) => n + (e.findings?.open ?? 0), 0);
    const facts: Record<
      SecurityTab,
      { value: string; unit: string; sub: string; alert: boolean }
    > = {
      overview: {
        value: String(test),
        unit: `of ${envs.length} are test`,
        sub: running
          ? `${running} security ${running === 1 ? "run" : "runs"} now`
          : "",
        alert: false,
      },
      authorisations: {
        value: String(valid),
        unit: "valid",
        sub: drafts
          ? `${drafts} ${drafts === 1 ? "draft waits" : "drafts wait"} for approval`
          : "",
        alert: drafts > 0,
      },
      runs: {
        value: String(running),
        unit: running === 1 ? "running" : "running",
        sub: valid ? "" : "no approved record yet",
        alert: false,
      },
      findings: {
        value: String(openFindings),
        unit: openFindings === 1 ? "open" : "open",
        sub: openFindings ? "block the Go/No-Go" : "",
        alert: openFindings > 0,
      },
      audit: {
        value: rows === null ? "…" : String(rows),
        unit: rows === 1 ? "row" : "rows",
        sub: "",
        alert: false,
      },
    };
    return TAB_ORDER.map((key) => ({
      key,
      ...TAB_META[key],
      ...facts[key],
      link: tabLink(key),
    }));
  });

  private readonly poll = new PagePoll(POLL_MS, () => this.tick());

  constructor() {
    // The tab and the environment filter live in the URL, so a reload, a
    // bookmark and the sidebar entries land on the same view.
    combineLatest([this.route.paramMap, this.route.queryParamMap])
      .pipe(debounceTime(0), takeUntilDestroyed(this.destroyRef))
      .subscribe(([p, q]) => {
        this.tab.set(tabOf(p.get("tab")));
        this.envFilter.set(q.get("env") ?? "");
      });
  }

  ngOnInit(): void {
    this.poll.start();
    this.loadApprovers();
  }

  /**
   * Who could approve, so the page can name them. Only an admin may list
   * users; for anyone else the page says "a person with the security role".
   */
  private loadApprovers(): void {
    if (!this.roles().includes("admin")) return;
    this.users.list().subscribe({
      next: (list) =>
        this.approvers.set(
          (list ?? [])
            .filter((u) => (u.roles ?? []).includes("security"))
            .map((u) => u.username),
        ),
      error: () => this.approvers.set(null),
    });
  }

  /** The button of the path's current step. */
  step(action: StepAction): void {
    switch (action) {
      case "environments":
        void this.router.navigate(["/environments"]);
        break;
      case "users":
        void this.router.navigate(["/users"]);
        break;
      case "resume":
        void this.resume();
        break;
      case "new-record":
        this.askRecords({ kind: "new" });
        break;
      case "show-drafts":
        this.askRecords({ kind: "show", state: "draft" });
        break;
      case "show-approved":
        this.askRecords({ kind: "show", state: "approved" });
        break;
    }
  }

  /** Go to the Authorisations tab and hand the list an ask. */
  private askRecords(ask: RecordsAsk): void {
    void this.router
      .navigate(tabLink("authorisations"), { queryParamsHandling: "merge" })
      .then(() => this.ask.set(ask));
  }

  ngOnDestroy(): void {
    this.poll.stop();
    this.health.destroy();
  }

  rel(iso: string | null | undefined): string {
    return ago(iso, this.now());
  }

  /** Read everything again now (after an act on this page). */
  reload(): void {
    this.tick();
    this.loadApprovers();
  }

  setEnv(env: string): void {
    void this.router.navigate([], {
      relativeTo: this.route,
      queryParams: { env: env || null },
      queryParamsHandling: "merge",
    });
  }

  /**
   * One poll beat for the whole page. The state call is the health probe
   * that feeds the stale chip; the others stay quiet on error.
   */
  private tick(): void {
    this.now.set(Date.now());
    this.beat.update((n) => n + 1);
    this.api.state().subscribe({
      next: (s) => {
        this.state.set(s);
        this.unreachable.set(false);
        this.health.markOk();
      },
      error: () => {
        // With nothing loaded the page says "not answering" instead of
        // zeros; with data on screen the stale chip says how old it is.
        this.unreachable.set(this.state() === null);
        this.health.markError();
      },
    });
    this.api.overview().subscribe({
      next: (o) => this.overview.set(o),
      error: () => {
        /* reported by the state poll above */
      },
    });
    this.api.records().subscribe({
      next: (rows) => this.records.set(rows),
      error: () => {
        /* reported by the state poll above */
      },
    });
    this.api.audit(1).subscribe({
      next: (page) => this.auditRows.set(page.rows[0]?.seq ?? 0),
      error: () => {
        /* reported by the state poll above */
      },
    });
  }

  async stopAll(): Promise<void> {
    const running = this.overview()?.running ?? 0;
    const ok = await this.ui.confirm(
      `Stop every security run now${
        running ? ` (${running} ${running === 1 ? "is" : "are"} running)` : ""
      }? New security runs are refused until a person with the security ` +
        `role resumes. Other runs of the platform are not touched.`,
      {
        title: "Stop all security runs",
        confirmLabel: "Stop all",
        danger: true,
      },
    );
    if (!ok) return;
    this.busy.set(true);
    this.api.stopAll().subscribe({
      next: (res) => {
        this.busy.set(false);
        this.ui.toast(
          "success",
          `Security runs are stopped. ${res.stopped.length} running ` +
            `${res.stopped.length === 1 ? "run was" : "runs were"} stopped.`,
        );
        this.tick();
      },
      error: (err) => {
        this.busy.set(false);
        this.ui.toast("error", refusalText(err, "Stop all was refused"));
        this.tick();
      },
    });
  }

  async resume(): Promise<void> {
    const ok = await this.ui.confirm(
      "Let security runs start again? Runs that were stopped stay stopped. " +
        "A new run still needs a test environment and an approved record.",
      { title: "Resume security runs", confirmLabel: "Resume" },
    );
    if (!ok) return;
    this.busy.set(true);
    this.api.resume().subscribe({
      next: () => {
        this.busy.set(false);
        this.ui.toast("success", "Security runs may start again.");
        this.tick();
      },
      error: (err) => {
        this.busy.set(false);
        this.ui.toast("error", refusalText(err, "Resume was refused"));
        this.tick();
      },
    });
  }
}
