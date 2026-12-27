import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  Input,
  Output,
} from "@angular/core";

import { IconComponent } from "../shared/ui/icon.component";
import { PathStep, StepAction, abilities } from "./security.model";
import { SECURITY_STYLES } from "./security.styles";

/**
 * "What to do next": the four steps from an empty installation to a security
 * run, with the state of each now and the one thing this person can do.
 *
 * It only shows what `pathSteps` worked out from the page's own data. The
 * button of a step asks the page to navigate or to open the form; no rule
 * lives here.
 */
@Component({
  selector: "app-security-path",
  standalone: true,
  imports: [IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="path" aria-label="What to do next">
      <header class="path__head">
        <strong>
          @if (current(); as c) {
            Next: {{ c.title.toLowerCase() }}
          } @else {
            Nothing waits for you here
          }
        </strong>
        <span class="who">
          <pp-icon name="user" [size]="13" />
          {{ username || "Not signed in" }}
          @for (r of roles; track r) {
            <span class="role">{{ r }}</span>
          } @empty {
            <span class="role role--none">no role</span>
          }
        </span>
      </header>

      <ol class="steps">
        @for (s of steps; track s.key; let i = $index) {
          <li
            class="step"
            [class.step--done]="s.state === 'done'"
            [class.step--next]="s.state === 'next'"
            [class.step--blocked]="s.state === 'blocked'"
            [attr.aria-current]="
              s.state === 'next' || s.state === 'blocked' ? 'step' : null
            "
          >
            <span class="step__dot" aria-hidden="true">
              @switch (s.state) {
                @case ("done") {
                  <pp-icon name="check" [size]="14" />
                }
                @case ("blocked") {
                  <pp-icon name="lock" [size]="13" />
                }
                @default {
                  {{ i + 1 }}
                }
              }
            </span>
            <span class="step__txt">
              <span class="step__title">
                {{ s.title }}
                <span class="step__state">{{ stateLabel(s) }}</span>
              </span>
              <span class="step__fact">{{ s.fact }}</span>
            </span>
          </li>
        }
      </ol>

      @if (current(); as c) {
        <div class="todo" [class.todo--blocked]="c.state === 'blocked'">
          <pp-icon
            [name]="c.state === 'blocked' ? 'lock' : 'chevron-right'"
            [size]="16"
          />
          <span>{{ c.todo }}</span>
          @if (c.action) {
            <button
              class="btn btn--primary"
              [disabled]="busy"
              (click)="act.emit(c.action)"
            >
              {{ c.actionLabel }}
            </button>
          }
        </div>
      }
      <p class="mine">
        With your roles you can {{ mine().can.join(", ") }}.
        @if (mine().cannot.length) {
          You cannot {{ mine().cannot.join(", ") }}.
        }
      </p>
    </section>
  `,
  styles: [
    SECURITY_STYLES,
    `
      :host {
        display: block;
      }
      .path {
        border: 1px solid var(--border);
        border-radius: var(--radius-lg, 10px);
        background: var(--bg-surface);
        padding: 12px 14px;
        display: flex;
        flex-direction: column;
        gap: 12px;
      }
      .path__head {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        flex-wrap: wrap;
        font-size: 14px;
      }
      .who {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        font-size: 12.5px;
        color: var(--text-secondary);
      }
      .mine {
        margin: 0;
        font-size: 12px;
        line-height: 1.45;
        color: var(--text-muted);
      }
      .role {
        font-size: 11px;
        font-weight: 600;
        padding: 1px 8px;
        border-radius: 999px;
        border: 1px solid var(--border);
        background: var(--bg-muted);
      }
      .role--none {
        color: var(--color-warning);
      }
      .steps {
        list-style: none;
        margin: 0;
        padding: 0;
        display: grid;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        gap: 8px;
      }
      .step {
        display: grid;
        grid-template-columns: 26px minmax(0, 1fr);
        gap: 9px;
        align-items: start;
        padding: 9px 10px;
        border-radius: var(--radius-md, 8px);
        border: 1px solid transparent;
        background: var(--bg-muted);
        color: var(--text-muted);
      }
      .step__dot {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 26px;
        height: 26px;
        border-radius: 50%;
        font-size: 12px;
        font-weight: 700;
        border: 1.5px solid currentColor;
      }
      .step__txt {
        display: flex;
        flex-direction: column;
        gap: 2px;
        min-width: 0;
      }
      .step__title {
        font-size: 13px;
        font-weight: 600;
        color: var(--text-primary);
        display: flex;
        flex-direction: column-reverse;
        gap: 1px;
      }
      .step__state {
        font-size: 11px;
        font-weight: 600;
        letter-spacing: 0.03em;
        text-transform: uppercase;
        color: var(--text-muted);
      }
      .step__fact {
        font-size: 12px;
        line-height: 1.4;
        color: var(--text-secondary);
        overflow-wrap: anywhere;
      }
      .step--done {
        color: var(--color-success);
      }
      .step--done .step__state {
        color: var(--color-success);
      }
      .step--next {
        color: var(--brand);
        border-color: var(--brand);
        background: color-mix(in srgb, var(--brand) 7%, var(--bg-surface));
      }
      .step--next .step__dot {
        background: var(--brand);
        border-color: var(--brand);
        color: var(--on-brand, #fff);
      }
      .step--next .step__state {
        color: var(--brand);
      }
      .step--blocked {
        color: var(--color-warning);
        border-color: color-mix(in srgb, var(--color-warning) 60%, transparent);
        background: color-mix(in srgb, var(--color-warning) 8%, transparent);
      }
      .step--blocked .step__state {
        color: var(--color-warning);
      }
      .todo {
        display: grid;
        grid-template-columns: max-content minmax(0, 1fr) max-content;
        gap: 10px;
        align-items: center;
        font-size: 13px;
        line-height: 1.45;
        padding: 10px 12px;
        border-radius: var(--radius-md, 8px);
        background: color-mix(in srgb, var(--brand) 7%, transparent);
      }
      .todo > pp-icon {
        color: var(--brand);
      }
      .todo--blocked {
        background: color-mix(in srgb, var(--color-warning) 9%, transparent);
      }
      .todo--blocked > pp-icon {
        color: var(--color-warning);
      }
      @media (max-width: 1000px) {
        .steps {
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }
      }
      @media (max-width: 640px) {
        .steps {
          grid-template-columns: 1fr;
        }
        .todo {
          grid-template-columns: max-content minmax(0, 1fr);
        }
        .todo > .btn {
          grid-column: 1 / -1;
        }
      }
    `,
  ],
})
export class SecurityPathComponent {
  @Input() steps: PathStep[] = [];
  @Input() roles: string[] = [];
  @Input() username = "";
  @Input() busy = false;
  @Output() readonly act = new EventEmitter<StepAction>();

  /** The step to act on: the first that is next or blocked. */
  current(): PathStep | undefined {
    return this.steps.find((s) => s.state === "next" || s.state === "blocked");
  }

  stateLabel(s: PathStep): string {
    return {
      done: "Done",
      next: "Next",
      blocked: "Blocked",
      later: "Later",
    }[s.state];
  }

  /** What the roles of this session allow. */
  mine(): { can: string[]; cannot: string[] } {
    return abilities(this.roles);
  }
}
