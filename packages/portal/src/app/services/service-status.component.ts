import {
  ChangeDetectionStrategy,
  Component,
  computed,
  input,
} from "@angular/core";
import { RouterLink } from "@angular/router";

import { IconComponent } from "../shared/ui/icon.component";
import {
  ServiceStatusRow,
  ago,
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
          [attr.data-tone]="tone(r.verdict)"
          [title]="title(r)"
          [attr.aria-label]="r.environment + ': ' + r.verdict"
        >
          <pp-icon [name]="icon(r.verdict)" [size]="11" />{{ r.environment }}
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
          [attr.data-tone]="tone(r.verdict)"
          [routerLink]="['/reports', r.run_id]"
          [title]="title(r) + ' Opens the run report.'"
        >
          <pp-icon [name]="icon(r.verdict)" [size]="13" />
          <strong>{{ r.environment }}</strong>
          <span>{{ r.verdict }}</span>
          @if (ago(r.finished_at)) {
            <small>{{ ago(r.finished_at) }}</small>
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
      .st--more {
        border-style: dashed;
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
  readonly short = computed(() => compactStatus(this.rows(), 3));

  readonly tone = verdictTone;
  readonly icon = verdictIcon;
  readonly ago = ago;

  title(r: ServiceStatusRow): string {
    return statusTitle(r);
  }
}
