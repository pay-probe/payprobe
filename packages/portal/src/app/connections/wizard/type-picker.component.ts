import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  Input,
  HostListener,
  Output,
} from "@angular/core";
import { RouterLink } from "@angular/router";

import { IconComponent } from "../../shared/ui/icon.component";
import { AdapterImpl } from "../connection.models";
import {
  CONNECTION_FAMILIES,
  CONNECTION_TYPES,
  ConnectionTypeCard,
} from "./connection-types";

/**
 * "+ New connection" (ADR-0017 decision 3): one card per connection type,
 * grouped by family. *Guided setup* opens the type's wizard; *Full editor*
 * opens today's form with that adapter chosen. Escape or the backdrop closes.
 */
@Component({
  selector: "pp-connection-type-picker",
  standalone: true,
  imports: [RouterLink, IconComponent],
  changeDetection: ChangeDetectionStrategy.Eager,
  template: `
    <div class="tp-backdrop" (click)="closed.emit()"></div>
    <div class="tp" role="dialog" aria-modal="true" aria-labelledby="tp-title">
      <div class="tp__head">
        <h3 id="tp-title">What do you want to connect?</h3>
        <button
          class="btn btn--ghost btn--sm"
          type="button"
          title="Close (Esc)"
          (click)="closed.emit()"
        >
          <pp-icon name="x" [size]="16" />
        </button>
      </div>
      <p class="muted tp__lead">
        A guided setup asks one thing at a time, proves it with a live check and
        saves an ordinary connection. The full editor shows every field at once.
      </p>
      @for (fam of families; track fam.key) {
        <div class="tp__fam">{{ fam.label }}</div>
        <div class="tp__grid">
          @for (t of typesOf(fam.key); track t.key) {
            <div class="tile" [class.tile--guided]="!!t.wizard">
              <div class="tile__top">
                <span class="tile__icon" [attr.data-family]="t.family">
                  <pp-icon [name]="t.icon" [size]="16" />
                </span>
                <div>
                  <div class="tile__name">{{ t.label }}</div>
                  <small class="muted">{{ t.sub }}</small>
                </div>
              </div>
              <ul>
                @for (b of t.bullets; track b) {
                  <li>{{ b }}</li>
                }
              </ul>
              <div class="tile__acts">
                @if (t.wizard) {
                  <a
                    class="btn btn--primary btn--sm"
                    [routerLink]="t.wizard"
                    [queryParams]="service ? { service: service } : {}"
                    (click)="closed.emit()"
                    >Guided setup</a
                  >
                }
                <button
                  type="button"
                  class="btn btn--sm"
                  [class.btn--ghost]="!!t.wizard"
                  (click)="editor.emit(t.adapter)"
                >
                  Full editor
                </button>
              </div>
            </div>
          }
        </div>
      }
    </div>
  `,
  styles: [
    `
      .tp-backdrop {
        position: fixed;
        inset: 0;
        background: var(--backdrop);
        z-index: var(--z-modal);
      }
      .tp {
        position: fixed;
        top: 50%;
        left: 50%;
        transform: translate(-50%, -50%);
        width: min(940px, calc(100vw - 2rem));
        max-height: calc(100vh - 3rem);
        overflow: auto;
        background: var(--bg-surface);
        border: 1px solid var(--border);
        border-radius: var(--radius-lg, 12px);
        padding: 1.1rem 1.25rem 1.25rem;
        z-index: var(--z-modal);
        color: var(--text-primary);
        box-shadow: var(--shadow-lg);
        display: flex;
        flex-direction: column;
        gap: 0.6rem;
      }
      .tp__head {
        display: flex;
        align-items: center;
        justify-content: space-between;
      }
      .tp__head h3 {
        margin: 0;
        font-size: 1.05rem;
      }
      .tp__lead {
        margin: 0;
        font-size: 0.82rem;
      }
      .tp__fam {
        margin-top: 0.35rem;
        font-size: 0.72rem;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        color: var(--text-muted);
      }
      .tp__grid {
        display: grid;
        grid-template-columns: repeat(3, minmax(0, 1fr));
        gap: 0.7rem;
      }
      .tile {
        border: 1px solid var(--border);
        border-radius: 10px;
        padding: 0.75rem 0.8rem;
        display: flex;
        flex-direction: column;
        gap: 0.45rem;
        background: var(--bg-base);
      }
      .tile--guided:hover,
      .tile--guided:focus-within {
        border-color: var(--color-primary);
      }
      .tile__top {
        display: flex;
        gap: 0.6rem;
        align-items: center;
      }
      .tile__icon {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 32px;
        height: 32px;
        border-radius: 8px;
        flex: none;
        color: var(--color-primary);
        background: color-mix(in srgb, var(--color-primary) 12%, transparent);
      }
      .tile__icon[data-family="apis"] {
        color: var(--color-info);
        background: color-mix(in srgb, var(--color-info) 12%, transparent);
      }
      .tile__icon[data-family="messaging"] {
        color: var(--color-success);
        background: color-mix(in srgb, var(--color-success) 12%, transparent);
      }
      .tile__name {
        font-weight: 600;
        font-size: 0.9rem;
      }
      .tile ul {
        margin: 0;
        padding-left: 1.05rem;
        font-size: 0.76rem;
        color: var(--text-secondary);
      }
      .tile__acts {
        display: flex;
        gap: 0.4rem;
        margin-top: auto;
        align-items: center;
      }
      .tile__acts a {
        text-decoration: none;
      }
      @media (max-width: 760px) {
        .tp__grid {
          grid-template-columns: 1fr;
        }
      }
    `,
  ],
})
export class ConnectionTypePickerComponent {
  readonly families = CONNECTION_FAMILIES;
  /** The service the new connection starts in (the page was opened from a
   *  service): the guided setups get it as `?service=`. */
  @Input() service = "";
  @Output() readonly closed = new EventEmitter<void>();
  /** Open the full editor on a blank connection of this adapter. */
  @Output() readonly editor = new EventEmitter<AdapterImpl>();

  typesOf(family: string): ConnectionTypeCard[] {
    return CONNECTION_TYPES.filter((t) => t.family === family);
  }

  @HostListener("document:keydown.escape")
  onEscape(): void {
    this.closed.emit();
  }
}
