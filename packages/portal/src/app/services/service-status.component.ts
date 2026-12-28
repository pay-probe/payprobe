import {
  ChangeDetectionStrategy,
  Component,
  computed,
  input,
} from "@angular/core";
import { RouterLink } from "@angular/router";

import { IconComponent } from "../shared/ui/icon.component";
import {
  ServiceBuild,
  ServiceStatusRow,
  ago,
  buildState,
  compactStatus,
  statusTitle,
  verdictIcon,
  verdictTone,
} from "./service.models";

/**
 * The status of one service (ADR-0022 Decision 15): one chip per
 * environment, the verdict of the run that finished last there and reached
 * the service. Color and icon say the verdict; the chip opens that run's
 * report. `compact` is the list-row form: no link (the row is a button),
 * at most three chips, the worst first.
 *
 * With `builds` (the record's declared builds) a chip whose verdict is about
 * another build than the one declared now is dashed and says so
 * (Decision 48): the verdict is true, and it is not about what is deployed.
 */
@Component({
  selector: "app-service-status",
  standalone: true,
  imports: [RouterLink, IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (compact()) {
      @for (r of short().shown; track r.environment) {
        <span
          class="st"
          [class.st--stale]="stale(r)"
          [attr.data-tone]="tone(r.verdict)"
          [title]="title(r)"
          [attr.aria-label]="
            r.environment +
            ': ' +
            r.verdict +
            (stale(r) ? ', declared build not tested' : '')
          "
        >
          <pp-icon [name]="icon(r.verdict)" [size]="11" />{{ r.environment }}
          @if (stale(r)) {
            <pp-icon name="clock" [size]="10" />
          }
        </span>
      }
      @if (short().hidden) {
        <span
          class="st st--more"
          [title]="
            short().hidden +
            ' more environment(s), none worse than the ones shown. Open the service to see them.'
          "
          >+{{ short().hidden }}</span
        >
      }
    } @else {
      @for (r of rows(); track r.environment) {
        <a
          class="st st--full"
          [class.st--stale]="stale(r)"
          [attr.data-tone]="tone(r.verdict)"
          [routerLink]="['/reports', r.run_id]"
          [title]="title(r) + ' Opens the run report.'"
        >
          <pp-icon [name]="icon(r.verdict)" [size]="13" />
          <strong>{{ r.environment }}</strong>
          <span>{{ r.verdict }}</span>
          @if (r.build) {
            <small class="mono">{{ r.build }}</small>
          }
          @if (ago(r.finished_at)) {
            <small>{{ ago(r.finished_at) }}</small>
          }
          @if (stale(r)) {
            <em class="st__stale"
              ><pp-icon name="clock" [size]="11" />
              {{ declared(r)?.version }} not tested</em
            >
          }
        </a>
      }
    }
  `,
  styles: [
    `
      :host {
        display: inline-flex;
        flex-wrap: wrap;
        gap: 5px;
        min-width: 0;
      }
      .st {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        max-width: 100%;
        padding: 1px 7px;
        border: 1px solid currentColor;
        border-radius: 999px;
        font-size: 0.7rem;
        line-height: 1.5;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
        color: var(--color-muted);
      }
      .st[data-tone="success"] {
        color: var(--color-success, #0c9b6f);
      }
      .st[data-tone="warning"] {
        color: var(--color-warning, #b4690e);
      }
      .st[data-tone="danger"] {
        color: var(--color-danger, #dc2626);
      }
      .st--more,
      .st--stale {
        border-style: dashed;
      }
      .st__stale {
        display: inline-flex;
        align-items: center;
        gap: 3px;
        font-style: normal;
        font-size: 0.7rem;
        color: var(--color-warning, #b4690e);
      }
      .mono {
        font-family: var(--font-mono, ui-monospace, monospace);
      }
      .st--full {
        gap: 6px;
        padding: 3px 10px;
        font-size: 0.78rem;
        text-decoration: none;
      }
      .st--full strong {
        color: var(--color-text);
        font-weight: 600;
      }
      .st--full small {
        color: var(--color-muted);
        font-size: 0.7rem;
      }
      .st--full:hover {
        background: var(--color-node);
      }
      .st--full:focus-visible {
        outline: 2px solid currentColor;
        outline-offset: 1px;
      }
    `,
  ],
})
export class ServiceStatusComponent {
  readonly rows = input<readonly ServiceStatusRow[]>([]);
  readonly compact = input(false);
  /** The declared builds of the service, by environment. */
  readonly builds = input<Record<string, ServiceBuild> | undefined>(undefined);
  readonly short = computed(() => compactStatus(this.rows(), 3));

  readonly tone = verdictTone;
  readonly icon = verdictIcon;
  readonly ago = ago;

  declared(r: ServiceStatusRow): ServiceBuild | undefined {
    return this.builds()?.[r.environment];
  }

  /** The verdict is about another build than the one declared now. */
  stale(r: ServiceStatusRow): boolean {
    return buildState(this.declared(r), r) === "untested";
  }

  title(r: ServiceStatusRow): string {
    return statusTitle(r, Date.now(), this.declared(r));
  }
}
