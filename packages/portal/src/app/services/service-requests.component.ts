import {
  ChangeDetectionStrategy,
  Component,
  computed,
  input,
  output,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";

import { BadgeComponent } from "../shared/ui/badge.component";
import { IconComponent } from "../shared/ui/icon.component";
import {
  InterfaceContract,
  contractName,
  coverageText,
} from "./contract.models";
import {
  filterRequests,
  requestCount,
  requestsByConnection,
} from "./request.models";
import {
  ServiceInterface,
  ServiceScenario,
  typeIcon,
  typeLabel,
} from "./service.models";
import { SERVICES_STYLES } from "./services.styles";

/**
 * The collection of a service (ADR-0022 Decision 24): its requests, grouped
 * by the connection each one reaches. A request is a scenario of one action
 * step; the registry marks it, this component only lays it out.
 */
@Component({
  selector: "app-service-requests",
  standalone: true,
  imports: [FormsModule, BadgeComponent, IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="sec">
      <div class="sec__head">
        <pp-icon name="send" [size]="16" /> Requests
        <span class="sec__n">{{ total() }}</span>
        <span class="spacer"></span>
        @if (total() > 8) {
          <input
            class="inline-input"
            type="text"
            placeholder="Filter requests…"
            aria-label="Filter requests"
            [ngModel]="query()"
            (ngModelChange)="query.set($event)"
          />
        }
      </div>

      @if (!interfaces().length) {
        <p class="empty">
          A request goes to a connection, and no connection names this service
          yet. Assign one below, then add the first request.
        </p>
      } @else {
        @for (g of shown(); track g.connection) {
          <div class="grp" [class.grp--off]="g.disabled">
            <div class="grp__head">
              <pp-icon [name]="typeIcon(g.type)" [size]="14" />
              <strong>{{ g.connection }}</strong>
              <span class="muted">{{ typeLabel(g.type) }}</span>
              @if (g.role === "stand_in") {
                <pp-badge
                  tone="info"
                  title="Inbound: PayProbe listens in place of the service on this connection"
                  >listens</pp-badge
                >
              }
              <span class="spacer"></span>
              @if (g.type === "http" && contracts()) {
                @if (g.contract; as c) {
                  <button
                    class="chip grp__contract"
                    [class.chip--on]="contractOpen() === g.connection"
                    [class.chip--warn]="c.covered < c.operations"
                    [title]="contractHint(g.connection, c)"
                    (click)="contract.emit(g.connection)"
                  >
                    <pp-icon name="book" [size]="12" />
                    {{ c.covered }}/{{ c.operations }}
                  </button>
                } @else {
                  <button
                    class="linkbtn"
                    [title]="
                      'Upload the OpenAPI file of ' +
                      g.connection +
                      ' and add its operations as requests'
                    "
                    (click)="contract.emit(g.connection)"
                  >
                    <pp-icon name="book" [size]="12" /> Contract
                  </button>
                }
              }
              <button
                class="linkbtn"
                [title]="'Add a request to ' + g.connection"
                (click)="create.emit(g.connection)"
              >
                <pp-icon name="plus" [size]="12" /> New request
              </button>
            </div>
            @for (r of g.requests; track r.id) {
              <button
                class="req"
                [class.req--on]="selected() === r.id"
                (click)="open.emit(r.id)"
                [title]="'Open ' + r.name"
              >
                <span class="req__main">
                  <code class="req__action">{{ r.action || "?" }}</code>
                  <span class="req__name">{{ r.name }}</span>
                </span>
                @if (r.connections.length > 1) {
                  <span
                    class="chip chip--off"
                    title="Reaches several connections of this service, through a group"
                    >{{ r.connections.length }} connections</span
                  >
                }
                <span
                  class="chip"
                  [class.chip--warn]="!r.checks"
                  [title]="
                    r.checks
                      ? 'Checks on the answer'
                      : 'No check: any reply that is not an error passes'
                  "
                  >{{ r.checks || "no" }}
                  {{ r.checks === 1 ? "check" : "checks" }}</span
                >
                <pp-icon name="chevron-right" [size]="13" />
              </button>
            } @empty {
              <p class="grp__none muted">
                No request yet.
                @if (g.role === "stand_in") {
                  PayProbe listens on this connection, so requests usually go to
                  the service's outbound connections.
                }
              </p>
            }
          </div>
        } @empty {
          <p class="muted">
            No request matches the filter.
            <button class="linkbtn" (click)="query.set('')">Clear</button>
          </p>
        }
      }
    </div>
  `,
  styles: [
    SERVICES_STYLES,
    `
      .grp {
        border: 1px solid var(--color-border);
        border-radius: 10px;
        margin-bottom: 0.55rem;
        overflow: hidden;
      }
      .grp--off {
        opacity: 0.7;
      }
      .grp__head {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 0.4rem 0.7rem;
        background: var(--color-node);
        font-size: 0.8rem;
        min-width: 0;
      }
      .grp__head pp-icon,
      .grp__head pp-badge {
        flex: none;
      }
      .grp__head strong,
      .grp__head .muted {
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .grp__head strong {
        flex: 0 0 auto;
        max-width: 55%;
      }
      .grp__head .muted {
        flex: 0 100 auto;
      }
      .grp__head .linkbtn {
        display: inline-flex;
        align-items: center;
        gap: 3px;
        flex: none;
        white-space: nowrap;
        text-decoration: none;
        font-size: 0.78rem;
      }
      .grp__contract {
        flex: none;
        white-space: nowrap;
      }
      .chip--on {
        border-color: var(--color-brand, #4a6fa5);
        box-shadow: 0 0 0 1px var(--color-brand, #4a6fa5);
      }
      .req .chip,
      .req pp-icon {
        flex: none;
        white-space: nowrap;
      }
      .grp__none {
        margin: 0;
        padding: 0.5rem 0.7rem;
        font-size: 0.78rem;
      }
      .req {
        display: flex;
        align-items: center;
        gap: 8px;
        width: 100%;
        padding: 0.42rem 0.7rem;
        border: none;
        border-top: 1px solid var(--color-border);
        background: none;
        color: inherit;
        font: inherit;
        font-size: 0.82rem;
        text-align: left;
        cursor: pointer;
      }
      .req:hover,
      .req--on {
        background: var(--color-node);
      }
      .req--on {
        box-shadow: inset 2px 0 0 var(--color-brand, #4a6fa5);
      }
      .req__main {
        display: flex;
        flex: 1 1 0;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 1px 8px;
        min-width: 0;
      }
      .req__action {
        flex: 0 1 auto;
        max-width: 100%;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        color: var(--color-brand, #4a6fa5);
        font-weight: 600;
      }
      .req__name {
        flex: 1 1 16ch;
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
    `,
  ],
})
export class ServiceRequestsComponent {
  /** The scenarios that cover the service, as the registry lists them. */
  readonly scenarios = input<ServiceScenario[]>([]);
  readonly interfaces = input<ServiceInterface[]>([]);
  /** The request open in the editor, if any. */
  readonly selected = input<string | null>(null);

  /** The connection whose contract is open beside the list, if any. */
  readonly contractOpen = input<string | null>(null);
  /** False when the registry is older than contracts: no control is shown. */
  readonly contracts = input(true);

  /** A request was clicked: its scenario id. */
  readonly open = output<string>();
  /** The contract control of a connection was clicked: its name. */
  readonly contract = output<string>();
  /** "New request" on a connection: its name. */
  readonly create = output<string>();

  readonly typeIcon = typeIcon;
  readonly typeLabel = typeLabel;
  readonly query = signal("");

  contractHint(connection: string, c: InterfaceContract): string {
    return (
      `${contractName(c)}: ${coverageText(c.covered, c.operations)}. ` +
      `Open the contract of ${connection}.`
    );
  }

  private readonly groups = computed(() =>
    requestsByConnection(this.scenarios(), this.interfaces()),
  );
  readonly total = computed(() => requestCount(this.groups()));
  readonly shown = computed(() => filterRequests(this.groups(), this.query()));
}
