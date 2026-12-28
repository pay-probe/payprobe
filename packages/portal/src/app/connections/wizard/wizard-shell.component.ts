import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  Input,
  Output,
} from "@angular/core";
import { RouterLink } from "@angular/router";

import { IconComponent } from "../../shared/ui/icon.component";
import { PageHeaderComponent } from "../../shared/ui/page-header.component";

/**
 * The frame every wizard shares (ADR-0017 decision 1): page header, a back
 * link, the step strip and the Back / Next footer. The wizard's own
 * component projects the current step's cards and owns the gates: Next is
 * enabled by `canNext`, and the strip jumps back to any finished step, never
 * forward past a gate. The connection wizards use it as it is; the New
 * service wizard (ADR-0022 Decision 50) names another back link and locks
 * the steps once its last step started to write.
 */
@Component({
  selector: "pp-wizard-shell",
  standalone: true,
  imports: [RouterLink, IconComponent, PageHeaderComponent],
  changeDetection: ChangeDetectionStrategy.Eager,
  styleUrl: "./wizard-shell.component.scss",
  template: `
    <div class="wz">
      <pp-page-header>
        <div subtitle class="wz__sub">
          @if (icon) {
            <span class="wz__icon"><pp-icon [name]="icon" [size]="15" /></span>
          }
          <span class="muted">{{ subtitle }}</span>
        </div>
      </pp-page-header>

      <div class="wz__body">
        <a class="back" [routerLink]="backLink">
          <pp-icon name="arrow-left" [size]="14" /> {{ backLabel }}
        </a>

        <ol class="steps" aria-label="Steps">
          @for (label of steps; track label; let i = $index) {
            <li
              [class.on]="step === i + 1"
              [class.done]="step > i + 1"
              [class.locked]="locked"
              [attr.aria-current]="step === i + 1 ? 'step' : null"
              (click)="jump(i + 1)"
            >
              <span class="steps__dot">
                @if (step > i + 1) {
                  <pp-icon name="check" [size]="12" />
                } @else {
                  {{ i + 1 }}
                }
              </span>
              <span class="steps__label">{{ label }}</span>
            </li>
          }
        </ol>

        <ng-content />

        <div class="nav">
          <button
            class="btn btn--ghost"
            [disabled]="step === 1 || locked"
            (click)="go(step - 1)"
          >
            Back
          </button>
          @if (!locked) {
            <span class="muted nav__hint">
              Nothing is saved until the last step; leaving leaves nothing
              behind.
            </span>
          }
          @if (step < steps.length) {
            <button
              class="btn btn--primary"
              [disabled]="!canNext"
              [title]="canNext ? '' : nextBlockedHint"
              (click)="go(step + 1)"
            >
              Next: {{ steps[step] }}
              <pp-icon name="chevron-right" [size]="14" />
            </button>
          }
        </div>
      </div>
    </div>
  `,
})
export class WizardShellComponent {
  /** One line under the page title: what this wizard connects. */
  @Input() subtitle = "";
  @Input() icon = "";
  /** Step labels in order; the current step is 1-based. */
  @Input({ required: true }) steps: string[] = [];
  @Input({ required: true }) step = 1;
  /** The current step's gate: Next stays disabled until it is true. */
  @Input() canNext = false;
  @Input() nextBlockedHint = "Finish this step first.";
  /** Where the link above the steps leads, and what it says. */
  @Input() backLink = "/connections";
  @Input() backLabel = "Connections";
  /** The last step started to write: no step can be opened any more. */
  @Input() locked = false;
  @Output() readonly stepChange = new EventEmitter<number>();

  go(n: number): void {
    if (this.locked || n < 1 || n > this.steps.length) return;
    if (n > this.step && !this.canNext) return;
    this.stepChange.emit(n);
  }

  /** The strip jumps back to a finished step; forward only through Next. */
  jump(n: number): void {
    if (!this.locked && n < this.step) this.stepChange.emit(n);
  }
}
