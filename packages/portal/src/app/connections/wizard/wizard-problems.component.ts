import { ChangeDetectionStrategy, Component, Input } from "@angular/core";

import { IconComponent } from "../../shared/ui/icon.component";

/** What still blocks the current wizard step, one line each (ADR-0017). */
@Component({
  selector: "pp-wizard-problems",
  standalone: true,
  imports: [IconComponent],
  changeDetection: ChangeDetectionStrategy.Eager,
  template: `
    @if (problems.length) {
      <ul class="problems" role="status">
        @for (p of problems; track p) {
          <li><pp-icon name="info" [size]="12" /> {{ p }}</li>
        }
      </ul>
    }
  `,
  styles: [
    `
      .problems {
        margin: 0;
        padding: 0;
        list-style: none;
        font-size: 0.78rem;
        color: var(--color-muted);
        display: flex;
        flex-direction: column;
        gap: 0.25rem;
      }
      .problems li {
        display: inline-flex;
        align-items: center;
        gap: 0.35rem;
      }
    `,
  ],
})
export class WizardProblemsComponent {
  @Input() problems: readonly string[] = [];
}
