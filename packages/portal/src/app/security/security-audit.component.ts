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
  ACTION_META,
  AuditRow,
  AuditVerdict,
  ChipMeta,
  actionMeta,
  ago,
  detailPairs,
  refusalText,
  shortHash,
  when,
} from "./security.model";
import { SECURITY_STYLES } from "./security.styles";

const PAGE = 100;

/**
 * Audit: the rows of the module's chain, newest first, and the check that
 * recomputes it. Read only: there is no route that changes a row.
 */
@Component({
  selector: "app-security-audit",
  standalone: true,
  imports: [FormsModule, IconComponent, AgChipComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="bar">
      <input
        type="search"
        class="bar__search"
        placeholder="Find by person, object or hash"
        aria-label="Find an audit row"
        [ngModel]="query()"
        (ngModelChange)="query.set($event)"
      />
      <select
        aria-label="Action"
        [ngModel]="action()"
        (ngModelChange)="action.set($event)"
      >
        <option value="">All actions</option>
        @for (a of actions; track a) {
          <option [value]="a">{{ meta(a).label }}</option>
        }
      </select>
      <span class="muted"
        >{{ shown().length }} of {{ rows().length }} loaded</span
      >
      <span class="spacer"></span>
      <button
        class="btn btn--primary"
        [disabled]="verifying()"
        title="Recompute every hash of the chain on the server"
        (click)="verify()"
      >
        <pp-icon name="shield" [size]="14" />
        {{ verifying() ? "Checking" : "Verify chain" }}
      </button>
    </div>

    @if (verdict(); as v) {
      <div class="verdict" [class.verdict--bad]="!v.ok" role="status">
        <pp-icon [name]="v.ok ? 'check' : 'alert-circle'" [size]="16" />
        <div>
          @if (v.ok) {
            <strong>The chain is intact: {{ v.rows }} rows.</strong>
            @if (v.head) {
              Head hash <code class="wrap">{{ v.head }}</code
              >. Keep it somewhere else: a later check with a different head for
              the same row count means rows were replaced.
            } @else {
              No row has been written yet.
            }
          } @else {
            <strong>The chain is broken at row {{ v.broken_at }}.</strong>
            {{ v.reason }}. Rows from there on cannot be trusted. Checked
            {{ v.rows }} rows.
          }
          <span class="muted"> Checked {{ rel(verifiedAt()) }}.</span>
        </div>
        @if (v.ok && v.head) {
          <button class="btn" (click)="copy(v.head)">
            <pp-icon name="copy" [size]="14" /> Copy hash
          </button>
        }
      </div>
    }
    @if (error()) {
      <p class="note note--bad" role="alert">
        <pp-icon name="alert-circle" [size]="14" />
        <span>{{ error() }}</span>
      </p>
    }

    @if (shown().length) {
      <div class="grid">
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>When</th>
              <th>Who</th>
              <th>Action</th>
              <th>Object</th>
              <th>Detail</th>
              <th>Row hash</th>
            </tr>
          </thead>
          <tbody>
            @for (r of shown(); track r.seq) {
              <tr>
                <td class="mono">{{ r.seq }}</td>
                <td>
                  <span [title]="r.ts">{{ date(r.ts) }}</span>
                  <span class="sub">{{ rel(r.ts) }}</span>
                </td>
                <td>
                  <span class="name">{{ r.actor }}</span>
                  @if (r.roles.length) {
                    <span class="sub">{{ r.roles.join(", ") }}</span>
                  }
                  @if (r.detail["dev"]) {
                    <span
                      class="sub warn"
                      title="Written while identities were not trusted on this installation. Not proof of who acted."
                      >dev mode</span
                    >
                  }
                </td>
                <td>
                  <app-ag-chip
                    [tone]="meta(r.action).tone"
                    [icon]="meta(r.action).icon"
                    [hint]="meta(r.action).hint"
                    >{{ meta(r.action).label }}</app-ag-chip
                  >
                </td>
                <td>
                  <span class="mono wrap">{{ r.object }}</span>
                  @if (r.object_hash) {
                    <span class="sub mono" [title]="r.object_hash"
                      >hash {{ short(r.object_hash) }}</span
                    >
                  }
                </td>
                <td>
                  @for (p of pairs(r); track $index) {
                    <span class="line wrap">{{ p }}</span>
                  }
                </td>
                <td class="mono" [title]="r.row_hash">
                  {{ short(r.row_hash) }}
                </td>
              </tr>
            }
          </tbody>
        </table>
      </div>
      @if (nextBefore()) {
        <div class="more">
          <button class="btn" [disabled]="loading()" (click)="older()">
            {{ loading() ? "Loading" : "Load older rows" }}
          </button>
        </div>
      }
    } @else if (rows().length) {
      <div class="empty">
        <strong>No loaded row matches the filter.</strong>
        Clear the search or the action above, or load older rows.
        @if (nextBefore()) {
          <div class="more">
            <button class="btn" [disabled]="loading()" (click)="older()">
              Load older rows
            </button>
          </div>
        }
      </div>
    } @else if (loaded()) {
      <div class="empty">
        <strong>No audit row yet.</strong>
        The first row is written when an admin classifies an environment or
        someone creates an authorisation record.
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
      .line {
        display: block;
      }
      .wrap {
        overflow-wrap: anywhere;
      }
      .warn {
        color: var(--color-warning);
      }
      td:nth-child(6) {
        max-width: 380px;
        font-size: 12.5px;
        color: var(--text-secondary);
      }
      .verdict {
        display: grid;
        grid-template-columns: max-content minmax(0, 1fr) max-content;
        gap: 10px;
        align-items: center;
        border-radius: var(--radius-md, 8px);
        padding: 10px 14px;
        font-size: 13px;
        line-height: 1.5;
        border: 1px solid
          color-mix(in srgb, var(--color-success) 55%, transparent);
        background: color-mix(in srgb, var(--color-success) 9%, transparent);
      }
      .verdict > pp-icon {
        color: var(--color-success);
      }
      .verdict--bad {
        border-color: color-mix(in srgb, var(--color-danger) 60%, transparent);
        background: color-mix(in srgb, var(--color-danger) 9%, transparent);
      }
      .verdict--bad > pp-icon {
        color: var(--color-danger);
      }
      .more {
        display: flex;
        justify-content: center;
        margin-top: 8px;
      }
    `,
  ],
})
export class SecurityAuditComponent {
  private readonly api = inject(SecurityApiService);
  private readonly ui = inject(UiService);

  /** The page clock, so "3 min ago" moves with the poll. */
  @Input() now = Date.now();
  /**
   * Changes on every poll of the page. The newest rows are read again; older
   * pages a person loaded stay on screen.
   */
  @Input() set beat(_: number) {
    this.refresh();
  }

  readonly rows = signal<AuditRow[]>([]);
  readonly nextBefore = signal<number | null>(null);
  readonly loaded = signal(false);
  readonly loading = signal(false);
  readonly error = signal("");
  readonly query = signal("");
  readonly action = signal("");
  readonly verdict = signal<AuditVerdict | null>(null);
  readonly verifiedAt = signal<string | null>(null);
  readonly verifying = signal(false);

  readonly actions = Object.keys(ACTION_META);

  readonly shown = computed(() => {
    const q = this.query().trim().toLowerCase();
    const action = this.action();
    return this.rows().filter(
      (r) =>
        (!action || r.action === action) &&
        (!q ||
          [
            r.actor,
            r.object,
            r.object_hash,
            r.row_hash,
            ...detailPairs(r.detail),
          ]
            .join(" ")
            .toLowerCase()
            .includes(q)),
    );
  });

  meta(action: string): ChipMeta {
    return actionMeta(action);
  }
  pairs(r: AuditRow): string[] {
    return detailPairs(r.detail);
  }
  short(hash: string): string {
    return shortHash(hash);
  }
  rel(iso: string | null | undefined): string {
    return ago(iso, this.now);
  }
  date(iso: string | null | undefined): string {
    return when(iso);
  }

  /** Read the newest page and put it in front of the rows already loaded. */
  private refresh(): void {
    this.api.audit(PAGE).subscribe({
      next: (page) => {
        const known = this.rows();
        const oldestNew = page.rows.length
          ? page.rows[page.rows.length - 1].seq
          : Infinity;
        // nothing loaded yet, or more rows arrived than one page holds: start
        // again from the newest page, so the list never has a hole in it
        if (!known.length || oldestNew > known[0].seq + 1) {
          this.rows.set(page.rows);
          this.nextBefore.set(page.next_before);
        } else {
          this.rows.set([
            ...page.rows,
            ...known.filter((r) => r.seq < oldestNew),
          ]);
        }
        this.loaded.set(true);
        this.error.set("");
      },
      error: (err) =>
        this.error.set(refusalText(err, "The audit rows could not be read")),
    });
  }

  older(): void {
    const before = this.nextBefore();
    if (!before || this.loading()) return;
    this.loading.set(true);
    this.api.audit(PAGE, before).subscribe({
      next: (page) => {
        this.rows.update((l) => [
          ...l,
          ...page.rows.filter((r) => !l.some((k) => k.seq === r.seq)),
        ]);
        this.nextBefore.set(page.next_before);
        this.loading.set(false);
      },
      error: (err) => {
        this.loading.set(false);
        this.error.set(refusalText(err, "Older rows could not be read"));
      },
    });
  }

  verify(): void {
    this.verifying.set(true);
    this.api.verifyAudit().subscribe({
      next: (v) => {
        this.verdict.set(v);
        this.verifiedAt.set(new Date().toISOString());
        this.verifying.set(false);
        this.error.set("");
      },
      error: (err) => {
        this.verifying.set(false);
        this.error.set(refusalText(err, "The chain could not be checked"));
      },
    });
  }

  copy(text: string): void {
    navigator.clipboard?.writeText(text).then(
      () => this.ui.toast("success", "Head hash copied."),
      () => this.ui.toast("error", "The browser refused to copy."),
    );
  }
}
