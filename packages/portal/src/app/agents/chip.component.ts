import { ChangeDetectionStrategy, Component, Input } from "@angular/core";

import { IconComponent } from "../shared/ui/icon.component";
import { Tone } from "./agents.model";

/**
 * A status chip with an icon: the one way the Agents page shows a state, a
 * mode, a trigger or a tier. Colors come from the design tokens (the same
 * tints as `pp-badge`), so the light and the dark theme both work.
 */
@Component({
  selector: "app-ag-chip",
  standalone: true,
  imports: [IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `<span
    class="chip"
    [class]="'chip t-' + tone"
    [class.chip--pulse]="pulse"
    [attr.title]="hint || null"
  >
    @if (icon) {
      <pp-icon [name]="icon" [size]="12" [strokeWidth]="2.2" />
    }
    <span class="chip__txt"><ng-content /></span>
  </span>`,
  styles: [
    `
      :host {
        display: inline-flex;
        min-width: 0;
      }
      .chip {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        max-width: 100%;
        padding: 3px 9px;
        border-radius: var(--radius-full, 999px);
        font-size: 11.5px;
        font-weight: var(--weight-medium, 500);
        line-height: 1.2;
        white-space: nowrap;
      }
      .chip__txt {
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .t-brand {
        background: color-mix(in srgb, var(--brand) 14%, transparent);
        color: var(--brand);
      }
      .t-success {
        background: color-mix(in srgb, var(--color-success) 16%, transparent);
        color: var(--color-success);
      }
      .t-warning {
        background: color-mix(in srgb, var(--color-warning) 18%, transparent);
        color: var(--color-warning);
      }
      .t-danger {
        background: color-mix(in srgb, var(--color-danger) 16%, transparent);
        color: var(--color-danger);
      }
      .t-info {
        background: color-mix(in srgb, var(--color-info) 16%, transparent);
        color: var(--color-info);
      }
      .t-neutral {
        background: var(--bg-muted);
        color: var(--text-secondary);
      }
      .chip--pulse pp-icon {
        animation: ag-chip-pulse 1.4s ease-in-out infinite;
      }
      @keyframes ag-chip-pulse {
        50% {
          opacity: 0.35;
        }
      }
      @media (prefers-reduced-motion: reduce) {
        .chip--pulse pp-icon {
          animation: none;
        }
      }
    `,
  ],
})
export class AgChipComponent {
  @Input() tone: Tone = "neutral";
  @Input() icon = "";
  /** Tooltip: what this state means for the operator. */
  @Input() hint = "";
  /** Animate the icon (something is running right now). */
  @Input() pulse = false;
}
