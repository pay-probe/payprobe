import {
  ChangeDetectionStrategy,
  Component,
  computed,
  input,
} from "@angular/core";
import { RouterLink } from "@angular/router";

import { BadgeComponent } from "../shared/ui/badge.component";
import { IconComponent } from "../shared/ui/icon.component";
import {
  SendAnswer,
  answerHeadline,
  expectedText,
  show,
} from "./request.models";
import { verdictIcon, verdictTone } from "./service.models";
import { SERVICES_STYLES } from "./services.styles";

/**
 * The answer of one Send (ADR-0022 Decision 26): the verdict, where it went,
 * each check with what was expected and what came back, the response and
 * the request as it was sent. Everything shown was redacted by the
 * orchestrator; this component formats, it hides nothing more.
 */
@Component({
  selector: "app-request-answer",
  standalone: true,
  imports: [RouterLink, BadgeComponent, IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (answer(); as a) {
      <div class="ans" [class.ans--stale]="stale()">
        <div class="ans__head">
          <pp-badge [tone]="tone()">
            <pp-icon [name]="icon()" [size]="12" /> {{ headline() }}
          </pp-badge>
          @if (a.mode === "mock") {
            <pp-badge
              tone="info"
              title="The environment's mode is mock: the mock adapter answered and nothing was dialled"
              >mock answer · nothing dialled</pp-badge
            >
          }
          <span class="muted">
            {{ a.environment }}
            @if (a.connection) {
              · {{ a.group ? "group" : "connection" }}
              <code>{{ a.connection }}</code>
            } @else {
              · the environment's own <code>{{ a.target }}</code> adapter
            }
          </span>
          <span class="spacer"></span>
          @if (stale()) {
            <span
              class="unsaved"
              title="The request was edited after this answer"
              >before your last edit</span
            >
          }
        </div>

        @if (a.error) {
          <p class="ans__error" role="alert">{{ a.error }}</p>
        }

        @if (a.assertions.length) {
          <table class="checks">
            <thead>
              <tr>
                <th></th>
                <th>Field</th>
                <th>Check</th>
                <th>Expected</th>
                <th>Got</th>
              </tr>
            </thead>
            <tbody>
              @for (c of a.assertions; track $index) {
                <tr [class.bad]="!c.passed">
                  <td>
                    <pp-icon
                      [name]="c.passed ? 'check-circle' : 'x'"
                      [size]="14"
                      [attr.aria-label]="c.passed ? 'passed' : 'failed'"
                    />
                  </td>
                  <td>
                    <code>{{ c.field }}</code>
                  </td>
                  <td>{{ c.operator }}</td>
                  <td>{{ text(c.expected) }}</td>
                  <td>{{ c.actual === null ? "no value" : text(c.actual) }}</td>
                </tr>
              }
            </tbody>
          </table>
        } @else if (a.status !== "error") {
          <p class="muted ans__note">
            The request holds no check: a reply without an error passes. Add a
            check to say what a good answer is.
          </p>
        }

        <div class="ans__io">
          <div>
            <div class="ans__label">Response</div>
            @if (a.response !== null && a.response !== undefined) {
              <pre>{{ show(a.response) }}</pre>
            } @else {
              <p class="muted ans__note">No response.</p>
            }
          </div>
          <details>
            <summary>Request as sent</summary>
            <pre>{{ show(a.request) }}</pre>
          </details>
        </div>

        <p class="muted ans__foot">
          Card numbers, PINs, keys and secret variables are masked or removed
          before the answer leaves the orchestrator. No run record is kept.
          @if (a.history_seq !== null) {
            It is in your
            <a class="link" [routerLink]="['/playground']"
              >Playground history</a
            >
            as entry {{ a.history_seq }}.
          }
        </p>
      </div>
    }
  `,
  styles: [
    SERVICES_STYLES,
    `
      .ans {
        margin-top: 0.8rem;
        padding: 0.8rem 0.9rem;
        border: 1px solid var(--color-border);
        border-radius: 10px;
        background: var(--color-bg);
      }
      .ans--stale {
        opacity: 0.75;
      }
      .ans__head {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
        font-size: 0.8rem;
      }
      .ans__error {
        margin: 0.6rem 0 0;
        padding: 0.5rem 0.7rem;
        border: 1px solid var(--color-danger, #c0504d);
        border-radius: 8px;
        color: var(--color-danger, #c0504d);
        font-size: 0.8rem;
        white-space: pre-wrap;
        word-break: break-word;
      }
      .ans__note {
        margin: 0.6rem 0 0;
        font-size: 0.78rem;
      }
      .checks {
        width: 100%;
        margin-top: 0.6rem;
        border-collapse: collapse;
        font-size: 0.8rem;
      }
      .checks th {
        text-align: left;
        font-weight: 500;
        color: var(--color-muted);
        padding: 3px 8px 3px 0;
        border-bottom: 1px solid var(--color-border);
      }
      .checks td {
        padding: 4px 8px 4px 0;
        border-bottom: 1px solid var(--color-border);
        vertical-align: top;
        word-break: break-word;
      }
      .checks td:first-child {
        width: 20px;
        color: var(--color-success, #2e9e6b);
      }
      .checks tr.bad td {
        color: var(--color-danger, #c0504d);
      }
      .ans__io {
        display: flex;
        flex-direction: column;
        gap: 0.6rem;
        margin-top: 0.7rem;
      }
      .ans__label,
      summary {
        font-size: 0.76rem;
        color: var(--color-muted);
        margin-bottom: 4px;
      }
      summary {
        cursor: pointer;
      }
      pre {
        margin: 0;
        padding: 0.6rem 0.7rem;
        max-height: 320px;
        overflow: auto;
        border: 1px solid var(--color-border);
        border-radius: 8px;
        background: var(--color-card);
        font-size: 0.76rem;
        line-height: 1.45;
        white-space: pre-wrap;
        word-break: break-word;
      }
      .ans__foot {
        margin: 0.7rem 0 0;
        font-size: 0.72rem;
        line-height: 1.45;
      }
    `,
  ],
})
export class RequestAnswerComponent {
  readonly answer = input<SendAnswer | null>(null);
  /** True when the request was edited after this answer came back. */
  readonly stale = input(false);

  readonly show = show;

  /** The status of a send in the board's vocabulary: `handled` is a pass. */
  private readonly verdict = computed(() => {
    const s = this.answer()?.status ?? "error";
    return s === "handled" ? "passed" : s;
  });
  readonly tone = computed(() => verdictTone(this.verdict()));
  readonly icon = computed(() => verdictIcon(this.verdict()));
  readonly headline = computed(() => {
    const a = this.answer();
    return a ? answerHeadline(a) : "";
  });

  text(value: unknown): string {
    return expectedText(value);
  }
}
