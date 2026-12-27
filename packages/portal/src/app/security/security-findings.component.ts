import {
  ChangeDetectionStrategy,
  Component,
  Input,
  computed,
  inject,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";

import { AgChipComponent } from "../agents/chip.component";
import { UiService } from "../shared/ui.service";
import { IconComponent } from "../shared/ui/icon.component";
import { SecurityApiService } from "./security-api.service";
import {
  Finding,
  FindingStatus,
  FindingsResponse,
  ago,
  findingEvidence,
  findingMeta,
  refusalText,
  severityMeta,
  when,
} from "./security.model";
import { SECURITY_STYLES } from "./security.styles";

/**
 * Findings: what a security run found, worst first, with the Go/No-Go over the
 * open set. A person with the security role may accept an open finding's risk
 * for a bounded window; a later run that comes back safe resolves it. The page
 * decides nothing — the verdict and the gate are the server's.
 */
@Component({
  selector: "app-security-findings",
  standalone: true,
  imports: [FormsModule, IconComponent, AgChipComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (data(); as d) {
      <div
        class="gate"
        [class.gate--go]="d.gate.verdict === 'GO'"
        [class.gate--no]="d.gate.verdict === 'NO_GO'"
        role="status"
      >
        <pp-icon
          [name]="d.gate.verdict === 'GO' ? 'check' : 'alert-circle'"
          [size]="18"
        />
        <div class="gate__txt">
          <strong>{{
            d.gate.verdict === "GO"
              ? "Go: no open security findings"
              : "No-Go: security findings block the sign-off"
          }}</strong>
          <span class="sub">
            {{ d.gate.counts.open }} open ·
            {{ d.gate.counts.accepted }} accepted ·
            {{ d.gate.counts.fixed }} fixed
            @if (d.gate.counts.expired) {
              · {{ d.gate.counts.expired }} with an expired acceptance
            }
            @if (d.gate.counts.tampered) {
              · {{ d.gate.counts.tampered }} tampered
            }
          </span>
        </div>
      </div>

      @if (d.gate.counts.tampered) {
        <p class="note note--bad" role="status">
          <pp-icon name="alert-circle" [size]="14" />
          <span
            >A finding's stored content does not match its hash. A row was
            changed outside the module. It is not trusted and it blocks the gate
            until a run writes it again.</span
          >
        </p>
      }

      <div class="filters">
        <button
          class="pill"
          [class.pill--on]="filter() === ''"
          (click)="filter.set('')"
        >
          All {{ d.findings.length }}
        </button>
        @for (s of statuses; track s) {
          <button
            class="pill"
            [class.pill--on]="filter() === s"
            (click)="filter.set(s)"
          >
            {{ s }} {{ count(d, s) }}
          </button>
        }
      </div>

      @if (shown().length) {
        <div class="grid">
          <table>
            <thead>
              <tr>
                <th></th>
                <th>Finding</th>
                <th>Severity</th>
                <th>Status</th>
                <th>Environment</th>
                <th>Last seen</th>
              </tr>
            </thead>
            <tbody>
              @for (f of shown(); track f.id) {
                <tr class="row" (click)="toggle(f.id)">
                  <td class="chev">
                    <pp-icon
                      [name]="open().has(f.id) ? 'chevron' : 'chevron-right'"
                      [size]="14"
                    />
                  </td>
                  <td>
                    <span class="name">{{ f.title }}</span>
                    <span class="sub mono">{{ f.check }} · {{ f.case }}</span>
                  </td>
                  <td>
                    <app-ag-chip [tone]="sev(f).tone" [icon]="sev(f).icon">{{
                      sev(f).label
                    }}</app-ag-chip>
                  </td>
                  <td>
                    <app-ag-chip
                      [tone]="meta(f).tone"
                      [icon]="meta(f).icon"
                      [hint]="meta(f).hint"
                      >{{ meta(f).label }}</app-ag-chip
                    >
                  </td>
                  <td>{{ f.environment }}</td>
                  <td [title]="date(f.last_seen)">{{ rel(f.last_seen) }}</td>
                </tr>
                @if (open().has(f.id)) {
                  <tr class="detail">
                    <td></td>
                    <td colspan="5">
                      <div class="dgrid">
                        <div>
                          <span class="k">Target</span>
                          <span class="mono">{{ f.target || "—" }}</span>
                        </div>
                        <div>
                          <span class="k">Control</span>
                          <span>{{ control(f) }}</span>
                        </div>
                        <div class="wide">
                          <span class="k">What to do</span>
                          <span>{{ f.fix }}</span>
                        </div>
                        @if (pci(f).length) {
                          <div>
                            <span class="k">PCI DSS</span>
                            <span class="mono">{{ pci(f).join(", ") }}</span>
                          </div>
                        }
                        <div>
                          <span class="k">First seen</span>
                          <span [title]="date(f.first_seen)"
                            >run {{ f.first_run }},
                            {{ rel(f.first_seen) }}</span
                          >
                        </div>
                        @for (line of evidence(f); track line) {
                          <div class="wide">
                            <span class="k">Evidence</span>
                            <span class="mono">{{ line }}</span>
                          </div>
                        }
                        @if (f.status === "accepted") {
                          <div class="wide">
                            <span class="k">Risk accepted</span>
                            <span
                              >by {{ f.accepted_by }} until
                              {{ f.accept_until }} — {{ f.accept_reason }}</span
                            >
                          </div>
                        }
                      </div>

                      @if (f.status === "open" && canAccept) {
                        @if (accepting() === f.id) {
                          <div class="accept">
                            <label>
                              Reason
                              <textarea
                                rows="2"
                                [(ngModel)]="reason"
                                placeholder="Why the risk is acceptable for now (a compensating control, a planned fix)"
                              ></textarea>
                            </label>
                            <label>
                              Until (date)
                              <input type="date" [(ngModel)]="until" />
                            </label>
                            <div class="accept__ops">
                              <button
                                class="btn btn--primary"
                                [disabled]="busy()"
                                (click)="confirmAccept(f)"
                              >
                                Accept the risk
                              </button>
                              <button class="btn" (click)="accepting.set(null)">
                                Cancel
                              </button>
                            </div>
                            <p class="sub">
                              An acceptance stops this finding blocking the gate
                              until the date passes, then it blocks again with
                              no new row. It is recorded in the audit.
                            </p>
                          </div>
                        } @else {
                          <button class="btn" (click)="startAccept(f.id)">
                            <pp-icon name="clock" [size]="14" /> Accept the
                            risk…
                          </button>
                        }
                      }
                    </td>
                  </tr>
                }
              }
            </tbody>
          </table>
        </div>
      } @else {
        <div class="empty">
          <strong>No findings{{ filter() ? " in this state" : "" }}.</strong>
          @if (!filter()) {
            A security run opens a finding when a control does not hold. Start
            one on the <strong>Runs</strong> tab. An environment with no
            findings has either passed or not been tested yet.
          }
        </div>
      }
    } @else if (error()) {
      <p class="note note--bad" role="status">
        <pp-icon name="alert-circle" [size]="14" />
        <span>{{ error() }}</span>
      </p>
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
      .gate {
        display: grid;
        grid-template-columns: max-content 1fr;
        gap: 10px;
        align-items: center;
        border-radius: var(--radius-md, 8px);
        padding: 10px 14px;
      }
      .gate__txt {
        display: flex;
        flex-direction: column;
      }
      .gate--go {
        border: 1px solid
          color-mix(in srgb, var(--color-success) 50%, transparent);
        background: color-mix(in srgb, var(--color-success) 9%, transparent);
      }
      .gate--go > pp-icon {
        color: var(--color-success);
      }
      .gate--no {
        border: 1px solid
          color-mix(in srgb, var(--color-danger) 55%, transparent);
        background: color-mix(in srgb, var(--color-danger) 9%, transparent);
      }
      .gate--no > pp-icon {
        color: var(--color-danger);
      }
      .filters {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
      }
      .pill {
        border: 1px solid var(--border);
        border-radius: 999px;
        background: var(--bg-surface);
        color: var(--text-secondary);
        padding: 4px 12px;
        font-size: 12px;
        cursor: pointer;
        text-transform: capitalize;
      }
      .pill--on {
        border-color: var(--brand);
        color: var(--brand);
        background: color-mix(in srgb, var(--brand) 8%, var(--bg-surface));
      }
      .row {
        cursor: pointer;
      }
      .row:hover {
        background: color-mix(in srgb, var(--brand) 4%, transparent);
      }
      .chev {
        width: 24px;
        color: var(--text-muted);
      }
      .detail > td {
        background: var(
          --bg-subtle,
          color-mix(in srgb, var(--brand) 3%, transparent)
        );
      }
      .dgrid {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 8px 24px;
        padding: 4px 0 10px;
      }
      .dgrid .wide {
        grid-column: 1 / -1;
      }
      .dgrid .k {
        display: block;
        font-size: 11px;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        color: var(--text-muted);
      }
      .accept {
        display: flex;
        flex-direction: column;
        gap: 8px;
        border-top: 1px dashed var(--border);
        padding-top: 10px;
        max-width: 560px;
      }
      .accept label {
        display: flex;
        flex-direction: column;
        gap: 4px;
        font-size: 12px;
        color: var(--text-secondary);
      }
      .accept textarea,
      .accept input {
        font: inherit;
        padding: 6px 8px;
        border: 1px solid var(--border);
        border-radius: 6px;
        background: var(--bg-surface);
        color: var(--text-primary);
      }
      .accept__ops {
        display: flex;
        gap: 8px;
      }
      @media (max-width: 720px) {
        .dgrid {
          grid-template-columns: 1fr;
        }
      }
    `,
  ],
})
export class SecurityFindingsComponent {
  private readonly api = inject(SecurityApiService);
  private readonly ui = inject(UiService);

  /** True when this person holds the security role (may accept a risk). */
  @Input() canAccept = false;
  @Input() now = Date.now();
  /** Changes on every poll of the page; the findings are read again. */
  @Input() set beat(_: number) {
    this.refresh();
  }

  readonly statuses: FindingStatus[] = ["open", "accepted", "fixed"];
  readonly data = signal<FindingsResponse | null>(null);
  readonly error = signal("");
  readonly filter = signal<FindingStatus | "">("");
  readonly open = signal<Set<string>>(new Set());
  readonly accepting = signal<string | null>(null);
  readonly busy = signal(false);
  reason = "";
  until = "";

  readonly shown = computed(() => {
    const d = this.data();
    if (!d) return [];
    const f = this.filter();
    return f ? d.findings.filter((x) => x.status === f) : d.findings;
  });

  count(d: FindingsResponse, s: FindingStatus): number {
    return d.findings.filter((x) => x.status === s).length;
  }

  meta(f: Finding) {
    return findingMeta(f);
  }
  sev(f: Finding) {
    return severityMeta(f.severity);
  }
  control(f: Finding): string {
    return String(f.detail["control"] ?? "");
  }
  pci(f: Finding): string[] {
    const p = f.detail["pci"];
    return Array.isArray(p) ? p.map(String) : [];
  }
  evidence(f: Finding): string[] {
    return findingEvidence(f.detail);
  }
  rel(iso: string | null | undefined): string {
    return ago(iso, this.now);
  }
  date(iso: string | null | undefined): string {
    return when(iso);
  }

  toggle(id: string): void {
    this.open.update((s) => {
      const next = new Set(s);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });
  }

  startAccept(id: string): void {
    this.reason = "";
    // default the acceptance to 90 days out (the ADR's ceiling for a risk).
    const d = new Date(this.now + 90 * 24 * 3600 * 1000);
    this.until = d.toISOString().slice(0, 10);
    this.accepting.set(id);
  }

  confirmAccept(f: Finding): void {
    const reason = this.reason.trim();
    if (!reason) {
      this.ui.toast("error", "An acceptance needs a reason.");
      return;
    }
    if (!this.until) {
      this.ui.toast("error", "An acceptance needs an 'until' date.");
      return;
    }
    // end of the chosen day, UTC
    const until = `${this.until}T23:59:59.999Z`;
    this.busy.set(true);
    this.api.acceptFinding(f.id, reason, until).subscribe({
      next: () => {
        this.busy.set(false);
        this.accepting.set(null);
        this.ui.toast(
          "success",
          "Risk accepted. The gate no longer blocks on it.",
        );
        this.refresh();
      },
      error: (err) => {
        this.busy.set(false);
        this.ui.toast("error", refusalText(err, "The acceptance was refused"));
      },
    });
  }

  private refresh(): void {
    this.api.findings().subscribe({
      next: (d) => {
        this.data.set(d);
        this.error.set("");
      },
      error: (err) => {
        if (!this.data())
          this.error.set(refusalText(err, "Findings could not be read"));
      },
    });
  }
}
