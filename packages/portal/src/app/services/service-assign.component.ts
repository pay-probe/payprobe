import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  Input,
  OnInit,
  Output,
  computed,
  inject,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { RouterLink } from "@angular/router";

import { Connection } from "../connections/connection.models";
import { ConnectionsService } from "../connections/connections.service";
import { UiService } from "../shared/ui.service";
import { BadgeComponent } from "../shared/ui/badge.component";
import { IconComponent } from "../shared/ui/icon.component";
import { describeError } from "./service-form.component";
import { typeIcon, typeLabel } from "./service.models";
import { ServicesService } from "./services.service";
import { SERVICES_STYLES } from "./services.styles";

/**
 * Put connections into services (ADR-0022 Decision 6). Membership is one
 * field on the connection, so every change here is an ordinary connection
 * save: the same write the connection editor makes.
 */
@Component({
  selector: "app-service-assign",
  standalone: true,
  imports: [FormsModule, RouterLink, IconComponent, BadgeComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="bar">
      <label class="search">
        <pp-icon name="search" [size]="14" />
        <input
          type="text"
          placeholder="Filter connections…"
          [ngModel]="query()"
          (ngModelChange)="query.set($event)"
        />
      </label>
      <label class="check">
        <input
          type="checkbox"
          [ngModel]="onlyUnassigned()"
          (ngModelChange)="onlyUnassigned.set($event)"
        />
        Only connections with no service
      </label>
      <span class="spacer"></span>
      <span class="muted">{{ rows().length }} of {{ all().length }}</span>
    </div>

    @if (!services.names().length) {
      <p class="empty">
        No service is registered yet. Create a service first, then assign its
        connections here.
      </p>
    } @else {
      @for (c of rows(); track c.name) {
        <div class="arow" [class.arow--busy]="busy() === c.name">
          <pp-icon [name]="icon(c)" [size]="16" />
          <div class="arow__main">
            <a
              class="link"
              [routerLink]="['/connections']"
              [queryParams]="{ edit: c.name }"
              title="Open in the connection editor"
              ><strong>{{ c.name }}</strong></a
            >
            <small class="muted">
              {{ label(c) }}
              @if (c.mode === "inbound") {
                · listens
              }
              @if (c.description) {
                · {{ c.description }}
              }
            </small>
          </div>
          @if (!c.service) {
            <pp-badge tone="warning">no service</pp-badge>
          }
          <select
            class="inline-input"
            [ngModel]="c.service || ''"
            (ngModelChange)="assign(c, $event)"
            [disabled]="busy() !== ''"
            [attr.aria-label]="'Service of ' + c.name"
          >
            <option value="">No service</option>
            @for (s of services.names(); track s) {
              <option [value]="s">{{ s }}</option>
            }
          </select>
          @if (target && c.service !== target) {
            <button
              type="button"
              class="chip"
              [disabled]="busy() !== ''"
              (click)="assign(c, target)"
              [title]="'Put ' + c.name + ' into ' + target"
            >
              <pp-icon name="plus" [size]="12" /> {{ target }}
            </button>
          }
        </div>
      } @empty {
        <p class="empty">
          @if (all().length === 0) {
            No connection is registered yet.
            <a class="link" routerLink="/connections">Create one</a>.
          } @else if (onlyUnassigned() && !query()) {
            Every connection belongs to a service.
          } @else {
            Nothing matches the filter.
          }
        </p>
      }
    }
  `,
  styles: [
    SERVICES_STYLES,
    `
      .bar {
        display: flex;
        align-items: center;
        gap: 12px;
        margin-bottom: 0.7rem;
        font-size: 0.8rem;
      }
      .search {
        display: flex;
        align-items: center;
        gap: 6px;
        padding: 4px 8px;
        border: 1px solid var(--color-border);
        border-radius: 8px;
        background: var(--color-bg);
        color: var(--color-muted);
      }
      .search input {
        border: none;
        background: none;
        outline: none;
        color: var(--color-text);
        font: inherit;
        min-width: 180px;
      }
      .check {
        display: inline-flex;
        align-items: center;
        gap: 6px;
      }
      .arow {
        display: flex;
        align-items: center;
        gap: 10px;
        padding: 0.5rem 0.2rem;
        border-bottom: 1px solid var(--color-border);
      }
      .arow--busy {
        opacity: 0.6;
      }
      .arow__main {
        flex: 1;
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: 2px;
      }
      .arow select {
        min-width: 180px;
      }
    `,
  ],
})
export class ServiceAssignComponent implements OnInit {
  readonly services = inject(ServicesService);
  private readonly conns = inject(ConnectionsService);
  private readonly ui = inject(UiService);

  /** A service to offer as a one-click target (the one open on the page). */
  @Input() target = "";
  /** Emitted after a connection changed service. */
  @Output() readonly changed = new EventEmitter<void>();

  readonly query = signal("");
  readonly onlyUnassigned = signal(true);
  /** Name of the connection being saved, or "". */
  readonly busy = signal("");

  readonly all = computed(() => this.conns.connections());
  readonly rows = computed(() => {
    const q = this.query().trim().toLowerCase();
    return this.all().filter((c) => {
      if (this.onlyUnassigned() && c.service) return false;
      if (!q) return true;
      return [c.name, c.description, c.service, this.label(c)]
        .filter(Boolean)
        .some((v) => String(v).toLowerCase().includes(q));
    });
  });

  ngOnInit(): void {
    this.conns.reload();
  }

  private typeKey(c: Connection): string {
    return c.adapter === "tcp" ? `tcp/${c.protocol}` : c.adapter;
  }
  label(c: Connection): string {
    return typeLabel(this.typeKey(c));
  }
  icon(c: Connection): string {
    return typeIcon(this.typeKey(c));
  }

  assign(c: Connection, service: string): void {
    if ((c.service || "") === service) return;
    this.busy.set(c.name);
    this.conns.save({ ...c, service }).subscribe({
      next: () => {
        this.busy.set("");
        this.ui.toast(
          "success",
          service
            ? `"${c.name}" now belongs to "${service}".`
            : `"${c.name}" belongs to no service.`,
        );
        this.conns.reload();
        this.services.reload();
        this.changed.emit();
      },
      error: (e) => {
        this.busy.set("");
        this.conns.reload();
        this.ui.toast(
          "error",
          describeError(e, `"${c.name}" was not changed.`),
        );
      },
    });
  }
}
