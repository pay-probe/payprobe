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
 * The frame every connection wizard shares (ADR-0017 decision 1): page
 * header, a back link, the step strip and the Back / Next footer. The type's
 * component projects the current step's cards and owns the gates: Next is
 * enabled by `canNext`, and the strip jumps back to any finished step, never
 * forward past a gate.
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
        <a class="back" routerLink="/connections">
          <pp-icon name="arrow-left" [size]="14" /> Connections
        </a>

        <ol class="steps" aria-label="Steps">
          @for (label of steps; track label; let i = $index) {
            <li
              [class.on]="step === i + 1"
              [class.done]="step > i + 1"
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
            [disabled]="step === 1"
            (click)="go(step - 1)"
          >
            Back
          </button>
          <span class="muted nav__hint">
            Nothing is saved until the last step; leaving leaves nothing behind.
          </span>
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
  @Output() readonly stepChange = new EventEmitter<number>();

  go(n: number): void {
    if (n < 1 || n > this.steps.length) return;
    if (n > this.step && !this.canNext) return;
    this.stepChange.emit(n);
  }

  /** The strip jumps back to a finished step; forward only through Next. */
  jump(n: number): void {
    if (n < this.step) this.stepChange.emit(n);
  }
}
