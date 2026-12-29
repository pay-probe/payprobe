import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  OnInit,
  computed,
  inject,
  signal,
  viewChild,
} from "@angular/core";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { FormsModule } from "@angular/forms";
import { ActivatedRoute, Router, RouterLink } from "@angular/router";
import { combineLatest } from "rxjs";

import { UiService } from "../shared/ui.service";
import { BadgeComponent } from "../shared/ui/badge.component";
import { ButtonComponent } from "../shared/ui/button.component";
import { CardComponent } from "../shared/ui/card.component";
import { IconComponent } from "../shared/ui/icon.component";
import { PageHeaderComponent } from "../shared/ui/page-header.component";
import { RequestEditorComponent } from "./request-editor.component";
import { contractName, coverageText } from "./contract.models";
import { SERVICES_FILE_NAME, saveBlob } from "./save-file";
import { ServiceAssignComponent } from "./service-assign.component";
import { ServiceBuildsComponent } from "./service-builds.component";
import { ServiceContractComponent } from "./service-contract.component";
import { ServiceFormComponent, describeError } from "./service-form.component";
import { ServiceGuideComponent } from "./service-guide.component";
import { ServiceImpactComponent } from "./service-impact.component";
import { ServiceRequestsComponent } from "./service-requests.component";
import { ServiceRunComponent } from "./service-run.component";
import { ServiceStatusComponent } from "./service-status.component";
import {
  LIFECYCLES,
  ServiceDetail,
  ServiceInterface,
  ServiceScenario,
  ServiceStatusRow,
  TIERS,
  ago,
  filterActive,
  gaps,
  label,
  lifecycleTone,
  tierTone,
  typeIcon,
  typeLabel,
} from "./service.models";
import { ServicesService } from "./services.service";
import { SERVICES_STYLES } from "./services.styles";

/** One shared empty list, so a row with no result never re-renders. */
const NO_STATUS: ServiceStatusRow[] = [];

/** What the right pane shows. */
type Pane = "none" | "view" | "edit" | "assign" | "request" | "contract";

/**
 * Services (ADR-0022): the systems under test. The list answers "what
 * exists, who owns it, what is not covered"; the detail answers "how do I
 * reach it in each environment, which requests can I send it and which
 * scenarios cover it". A request opens in the editor beside its collection
 * (`?request=<scenario id>`, or `?request=new&connection=<name>`); the
 * contract of a connection opens the same way (`?contract=<connection>`).
 */
@Component({
  selector: "app-services",
  standalone: true,
  imports: [
    FormsModule,
    RouterLink,
    PageHeaderComponent,
    ButtonComponent,
    IconComponent,
    BadgeComponent,
    CardComponent,
    ServiceFormComponent,
    ServiceAssignComponent,
    ServiceBuildsComponent,
    ServiceContractComponent,
    ServiceGuideComponent,
    ServiceImpactComponent,
    ServiceRequestsComponent,
    ServiceRunComponent,
    ServiceStatusComponent,
    RequestEditorComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="sv">
      <pp-page-header
        subtitle="The systems you test: who owns each, how to reach it in every environment, the requests you can send it, and which scenarios cover it."
      >
        <pp-button
          variant="ghost"
          icon="help"
          (click)="guideOpen.set(!guideOpen())"
          >{{ guideOpen() ? "Hide guide" : "Guide" }}</pp-button
        >
        <pp-button variant="ghost" icon="plug" (click)="open('assign')"
          >Assign connections</pp-button
        >
        <pp-button
          variant="ghost"
          icon="download"
          title="Download every service as one file that Import reads"
          [disabled]="exporting() || !svc.services().length"
          (click)="exportFile()"
          >Export</pp-button
        >
        <pp-button
          variant="ghost"
          icon="upload"
          title="Register many services from a file"
          (click)="open('import')"
          >Import</pp-button
        >
        <pp-button variant="primary" icon="plus" (click)="open('new')"
          >New service</pp-button
        >
      </pp-page-header>

      @if (guideOpen()) {
        <app-service-guide />
      }

      @if (svc.error(); as err) {
        <p class="banner banner--bad">
          <pp-icon name="info" [size]="16" /> {{ err }}
          <button class="linkbtn" (click)="svc.reload()">Try again</button>
        </p>
      }
      @if (svc.list(); as l) {
        @if (l.unassigned_connections > 0) {
          <p class="banner">
            <pp-icon name="info" [size]="16" />
            <span
              ><strong>{{ l.unassigned_connections }}</strong>
              {{
                l.unassigned_connections === 1
                  ? "connection belongs"
                  : "connections belong"
              }}
              to no service. Scenarios that use them count for no service.</span
            >
            <button class="linkbtn" (click)="open('assign')">Assign</button>
          </p>
        }
      }

      <div class="sv__body">
        <aside class="sv__list">
          <div class="search">
            <pp-icon name="search" [size]="14" />
            <input
              type="text"
              placeholder="Name, title, owner, tag…"
              [ngModel]="svc.filter().query"
              (ngModelChange)="svc.patchFilter({ query: $event })"
            />
            @if (svc.filter().query) {
              <button
                class="iconbtn"
                title="Clear"
                (click)="svc.patchFilter({ query: '' })"
              >
                <pp-icon name="x" [size]="13" />
              </button>
            }
          </div>
          <div class="filters">
            <select
              [ngModel]="svc.filter().owner"
              (ngModelChange)="svc.patchFilter({ owner: $event })"
              aria-label="Owner"
            >
              <option value="">Any owner</option>
              @for (o of svc.list()?.owners ?? []; track o) {
                <option [value]="o">{{ o }}</option>
              }
            </select>
            <select
              [ngModel]="svc.filter().tier"
              (ngModelChange)="svc.patchFilter({ tier: $event })"
              aria-label="Tier"
            >
              <option value="">Any tier</option>
              @for (t of tiers; track t.value) {
                <option [value]="t.value">{{ t.label }}</option>
              }
            </select>
            <select
              [ngModel]="svc.filter().lifecycle"
              (ngModelChange)="svc.patchFilter({ lifecycle: $event })"
              aria-label="Lifecycle"
            >
              <option value="">Any lifecycle</option>
              @for (lc of lifecycles; track lc.value) {
                <option [value]="lc.value">{{ lc.label }}</option>
              }
            </select>
            <select
              [ngModel]="svc.filter().tag"
              (ngModelChange)="svc.patchFilter({ tag: $event })"
              aria-label="Tag"
            >
              <option value="">Any tag</option>
              @for (t of svc.list()?.tags ?? []; track t) {
                <option [value]="t">{{ t }}</option>
              }
            </select>
          </div>
          <div class="list-head">
            <span
              >{{ svc.filtered().length }} of
              {{ svc.services().length }} service(s)</span
            >
            @if (retiredCount()) {
              <label
                class="check"
                title="Retired services are hidden by default"
              >
                <input
                  type="checkbox"
                  [ngModel]="svc.filter().showRetired"
                  (ngModelChange)="svc.patchFilter({ showRetired: $event })"
                />
                retired ({{ retiredCount() }})
              </label>
            }
            <span class="spacer"></span>
            @if (filterOn()) {
              <button class="linkbtn" (click)="svc.clearFilter()">Clear</button>
            }
            <button class="iconbtn" (click)="svc.reload()" title="Refresh">
              <pp-icon name="activity" [size]="16" />
            </button>
          </div>

          @if (svc.boardError() && svc.services().length) {
            <p class="list-note" role="status">
              <pp-icon name="info" [size]="13" />
              <span
                >Last results are not {{ svc.board() ? "refreshed" : "shown" }}.
                {{ svc.boardError() }}</span
              >
              <button class="linkbtn" (click)="svc.reloadBoard()">
                Try again
              </button>
            </p>
          }

          @for (s of svc.filtered(); track s.name) {
            <button
              class="row"
              [class.active]="selected() === s.name"
              [class.row--retired]="s.lifecycle === 'retired'"
              (click)="select(s.name)"
            >
              <div class="row__main">
                <span class="row__name">
                  <strong>{{ s.title || s.name }}</strong>
                  @if (s.tier === "critical") {
                    <pp-badge tone="danger">critical</pp-badge>
                  }
                  @if (s.lifecycle !== "active") {
                    <pp-badge [tone]="lifecycleTone(s.lifecycle)">{{
                      s.lifecycle
                    }}</pp-badge>
                  }
                </span>
                <small class="muted row__sub">
                  <code>{{ s.name }}</code>
                  @if (s.owner) {
                    <span>· {{ s.owner }}</span>
                  }
                </small>
                <small class="row__counts">
                  <span title="Connections PayProbe calls"
                    >{{ s.interfaces }} interface(s)</span
                  >
                  @if (s.stand_ins) {
                    <span title="Connections where PayProbe stands in"
                      >· {{ s.stand_ins }} stand-in(s)</span
                    >
                  }
                  @if (s.requests) {
                    <span title="Single requests in its collection"
                      >· {{ s.requests }} request(s)</span
                    >
                  }
                  @if (s.operations) {
                    <span
                      title="Operations of its contracts that a request or a step calls"
                      >· {{ s.operations_covered ?? 0 }}/{{
                        s.operations
                      }}
                      operations</span
                    >
                  }
                  <span
                    title="Scenarios of several steps that cover the service"
                    >· {{ s.scenarios - (s.requests ?? 0) }} scenario(s)</span
                  >
                </small>
                @if (gaps(s).length) {
                  <span class="row__gaps">
                    @for (g of gaps(s); track g) {
                      <span class="chip chip--warn">{{ g }}</span>
                    }
                  </span>
                }
                @if (statusRows(s.name).length) {
                  <app-service-status
                    [compact]="true"
                    [rows]="statusRows(s.name)"
                    [builds]="s.builds"
                  />
                }
              </div>
            </button>
          } @empty {
            @if (svc.loading() && !svc.list()) {
              <p class="muted pad">Loading…</p>
            } @else if (svc.services().length) {
              <p class="muted pad">
                No service matches the filters.
                <button class="linkbtn" (click)="svc.clearFilter()">
                  Clear
                </button>
              </p>
            } @else if (!svc.error()) {
              <p class="muted pad">
                No service is registered. A fresh installation is empty: you
                register the systems you test.
              </p>
            }
          }
        </aside>

        <section class="sv__pane">
          @switch (pane()) {
            @case ("edit") {
              @if (detail(); as d) {
                <pp-card
                  [heading]="'Edit ' + (d.title || d.name)"
                  subheading="Fields that differ from the saved record are marked on the left."
                >
                  <app-service-form
                    [record]="d"
                    [owners]="svc.list()?.owners ?? []"
                    [serviceNames]="svc.names()"
                    (saved)="afterSave($event)"
                    (cancelled)="pane.set('view')"
                  />
                </pp-card>
              }
            }
            @case ("assign") {
              <pp-card
                heading="Assign connections"
                subheading="A connection names one service. Every change is saved at once, as an ordinary connection save."
              >
                <div card-actions>
                  <button class="iconbtn" title="Close" (click)="closePane()">
                    <pp-icon name="x" [size]="16" />
                  </button>
                </div>
                <app-service-assign
                  [target]="selected() || ''"
                  (changed)="refreshDetail()"
                />
              </pp-card>
            }
            @case ("contract") {
              @if (detail(); as d) {
                <pp-card
                  [heading]="'Contract of ' + contractConnection()"
                  subheading="What this API says it offers, and which of it a request or a scenario already calls."
                >
                  <div card-actions>
                    <button
                      class="iconbtn"
                      title="Close"
                      (click)="closeContract()"
                    >
                      <pp-icon name="x" [size]="16" />
                    </button>
                  </div>
                  <div class="rqpane">
                    <aside class="rqpane__coll">
                      <app-service-requests
                        [scenarios]="d.scenarios"
                        [interfaces]="d.interfaces"
                        [contractOpen]="contractConnection()"
                        [contracts]="contractsKnown(d)"
                        (open)="openRequest($event)"
                        (create)="newRequest($event)"
                        (contract)="openContract($event)"
                      />
                    </aside>
                    @if (contractInterface(d); as i) {
                      <app-service-contract
                        [connection]="i.connection"
                        [address]="i.address"
                        [present]="!!i.contract"
                        (changed)="afterContractChange()"
                        (openRequest)="openRequest($event)"
                      />
                    } @else {
                      <p class="empty">
                        No connection named
                        <code>{{ contractConnection() }}</code> belongs to this
                        service.
                      </p>
                    }
                  </div>
                </pp-card>
              } @else if (detailError()) {
                <p class="empty">{{ detailError() }}</p>
              } @else {
                <p class="muted pad">Loading…</p>
              }
            }
            @case ("request") {
              @if (detail(); as d) {
                <pp-card
                  [heading]="requestId() ? 'Request' : 'New request'"
                  [subheading]="
                    'One call to ' +
                    (d.title || d.name) +
                    '. Stored as a scenario of one step.'
                  "
                >
                  <div card-actions>
                    <button
                      class="iconbtn"
                      title="Close"
                      (click)="closeRequest()"
                    >
                      <pp-icon name="x" [size]="16" />
                    </button>
                  </div>
                  <div class="rqpane">
                    <aside class="rqpane__coll">
                      <app-service-requests
                        [scenarios]="d.scenarios"
                        [interfaces]="d.interfaces"
                        [selected]="requestId()"
                        [contracts]="contractsKnown(d)"
                        (open)="openRequest($event)"
                        (create)="newRequest($event)"
                        (contract)="openContract($event)"
                      />
                    </aside>
                    <app-request-editor
                      [serviceLabel]="d.title || d.name"
                      [interfaces]="d.interfaces"
                      [requestId]="requestId()"
                      [connection]="requestConnection()"
                      (saved)="afterRequestSave($event)"
                      (removed)="afterRequestRemove()"
                      (closed)="closeRequest()"
                    />
                  </div>
                </pp-card>
              } @else if (detailError()) {
                <p class="empty">{{ detailError() }}</p>
              } @else {
                <p class="muted pad">Loading…</p>
              }
            }
            @case ("view") {
              @if (detail(); as d) {
                <pp-card
                  [heading]="d.title || d.name"
                  [subheading]="headline(d)"
                >
                  <div card-actions class="head-actions">
                    <pp-badge [tone]="lifecycleTone(d.lifecycle)">{{
                      label(lifecycles, d.lifecycle)
                    }}</pp-badge>
                    <pp-badge [tone]="tierTone(d.tier)"
                      >{{ label(tiers, d.tier) }} tier</pp-badge
                    >
                    <pp-button
                      variant="ghost"
                      size="sm"
                      icon="pencil"
                      (click)="pane.set('edit')"
                      >Edit</pp-button
                    >
                    <pp-button
                      variant="ghost"
                      size="sm"
                      icon="x"
                      title="Delete the service. Refused while a connection or another service names it."
                      (click)="remove(d)"
                      >Delete</pp-button
                    >
                  </div>

                  <div class="facts">
                    <span
                      >Name <code>{{ d.name }}</code></span
                    >
                    <span
                      >Owner <strong>{{ d.owner || "not set" }}</strong></span
                    >
                    @if (d.contact) {
                      <span
                        >Contact <strong>{{ d.contact }}</strong></span
                      >
                    }
                    @if (ago(d.updated_at)) {
                      <span class="muted">changed {{ ago(d.updated_at) }}</span>
                    }
                  </div>
                  @if (d.description) {
                    <p class="desc">{{ d.description }}</p>
                  }
                  @if (d.tags.length || d.links.length) {
                    <div class="chips">
                      @for (t of d.tags; track t) {
                        <button
                          class="chip"
                          title="Filter the list by this tag"
                          (click)="svc.patchFilter({ tag: t })"
                        >
                          {{ t }}
                        </button>
                      }
                      @for (l of d.links; track l.url) {
                        <a
                          class="chip link"
                          [href]="l.url"
                          target="_blank"
                          rel="noopener noreferrer"
                          ><pp-icon name="globe" [size]="12" /> {{ l.label }}</a
                        >
                      }
                    </div>
                  }
                  @if (deleteBlock(); as b) {
                    <div class="problems">
                      Not deleted. It is still referenced:
                      @if (b.connections.length) {
                        connections {{ b.connections.join(", ") }}.
                      }
                      @if (b.services.length) {
                        Services that depend on it:
                        {{ b.services.join(", ") }}.
                      }
                      Clear these first. Nothing is cascaded.
                    </div>
                  }

                  <!-- last result per environment, and run -->
                  <div class="sec">
                    <div class="sec__head sec__head--wrap">
                      <pp-icon name="activity" [size]="16" /> Last result per
                      environment
                      @if (svc.board()) {
                        <span class="sec__n">{{
                          statusRows(d.name).length
                        }}</span>
                      }
                      <span class="spacer"></span>
                      <app-service-run
                        [service]="d.name"
                        [label]="d.title || d.name"
                        [scenarios]="d.scenarios.length"
                        [requests]="requestTotal(d)"
                        [unsupported]="svc.boardMissing()"
                      />
                    </div>
                    @if (statusRows(d.name).length) {
                      <app-service-status
                        [rows]="statusRows(d.name)"
                        [builds]="d.builds"
                      />
                      @if (svc.boardError(); as be) {
                        <p class="muted note">
                          Not refreshed. {{ be }}
                          <button class="linkbtn" (click)="svc.reloadBoard()">
                            Try again
                          </button>
                        </p>
                      }
                    } @else if (svc.boardError(); as be) {
                      <p class="empty">
                        The last results are not shown. {{ be }}
                        <button class="linkbtn" (click)="svc.reloadBoard()">
                          Try again
                        </button>
                      </p>
                    } @else if (svc.board() === null) {
                      <p class="muted note">Loading…</p>
                    } @else {
                      <p class="empty">
                        No run has reached this service yet. A result is filed
                        when a run that names an environment finishes and one of
                        its scenarios reached a connection of this service.
                        Debug runs, cancelled runs and runs with an inline
                        environment file nothing.
                      </p>
                    }
                  </div>

                  <!-- builds: what is deployed, and what the last run judged -->
                  <app-service-builds
                    [service]="d.name"
                    [builds]="d.builds"
                    [status]="statusRows(d.name)"
                    (changed)="refreshDetail()"
                  />

                  <!-- the collection: the requests of the service -->
                  <app-service-requests
                    [scenarios]="d.scenarios"
                    [interfaces]="d.interfaces"
                    [contracts]="contractsKnown(d)"
                    (open)="openRequest($event)"
                    (create)="newRequest($event)"
                    (contract)="openContract($event)"
                  />

                  <!-- interfaces -->
                  <div class="sec">
                    <div class="sec__head">
                      <pp-icon name="plug" [size]="16" /> Connections
                      <span class="sec__n">{{ d.interfaces.length }}</span>
                      <span class="spacer"></span>
                      <button class="linkbtn" (click)="open('assign')">
                        Assign connections
                      </button>
                    </div>
                    @for (i of d.interfaces; track i.connection) {
                      <div class="irow" [class.irow--off]="i.disabled">
                        <pp-icon [name]="typeIcon(i.type)" [size]="16" />
                        <div class="irow__main">
                          <span class="irow__name">
                            <a
                              class="link"
                              [routerLink]="['/connections']"
                              [queryParams]="{ edit: i.connection }"
                              title="Open in the connection editor"
                              ><strong>{{ i.connection }}</strong></a
                            >
                            <span class="muted">{{ typeLabel(i.type) }}</span>
                            @if (i.role === "stand_in") {
                              <pp-badge
                                tone="info"
                                title="Inbound: PayProbe listens in place of this service"
                                >stand-in · listens</pp-badge
                              >
                            } @else {
                              <pp-badge
                                tone="neutral"
                                title="Outbound: PayProbe calls the service"
                                >interface · calls</pp-badge
                              >
                            }
                            @if (i.default) {
                              <pp-badge
                                tone="brand"
                                title="Steps with no pick of this type resolve here"
                                >type default</pp-badge
                              >
                            }
                            @if (i.disabled) {
                              <pp-badge tone="warning">disabled</pp-badge>
                            }
                          </span>
                          <span class="irow__addr">
                            <code>{{ i.address || "no address" }}</code>
                            @if (i.channel) {
                              <span class="muted">carries</span>
                              <code>{{ i.channel }}</code>
                            }
                          </span>
                          @if (i.environments.length) {
                            <span class="irow__envs">
                              @for (e of i.environments; track e.environment) {
                                <span
                                  class="chip"
                                  title="This environment overrides the address"
                                  ><strong>{{ e.environment }}</strong>
                                  {{ e.address
                                  }}{{
                                    e.channel ? " · " + e.channel : ""
                                  }}</span
                                >
                              }
                            </span>
                          }
                          @if (i.contract; as c) {
                            <span class="irow__addr">
                              <button
                                class="chip"
                                [class.chip--warn]="c.covered < c.operations"
                                title="Open the contract: its operations and which of them are called"
                                (click)="openContract(i.connection)"
                              >
                                <pp-icon name="book" [size]="12" />
                                {{ contractName(c) }}
                              </button>
                              <span class="muted">{{
                                coverageText(c.covered, c.operations)
                              }}</span>
                            </span>
                          } @else if (i.type === "http" && contractsKnown(d)) {
                            <span class="irow__addr">
                              <button
                                class="linkbtn"
                                title="Upload the OpenAPI file of this API and add its operations as requests"
                                (click)="openContract(i.connection)"
                              >
                                Add a contract
                              </button>
                            </span>
                          }
                          @if (i.description) {
                            <small class="muted">{{ i.description }}</small>
                          }
                        </div>
                      </div>
                    } @empty {
                      <p class="empty">
                        No connection names this service, so nothing can cover
                        it. Open a connection and pick
                        <code>{{ d.name }}</code> in its Service field, or
                        <button class="linkbtn" (click)="open('assign')">
                          assign connections here</button
                        >.
                      </p>
                    }
                  </div>

                  <!-- scenarios -->
                  <div class="sec">
                    <div class="sec__head">
                      <pp-icon name="flow" [size]="16" /> Scenarios that cover
                      it
                      <span class="sec__n">{{ longer(d).length }}</span>
                      <span class="spacer"></span>
                      @if (longer(d).length > 8) {
                        <input
                          class="inline-input"
                          type="text"
                          placeholder="Filter scenarios…"
                          [ngModel]="scenarioQuery()"
                          (ngModelChange)="scenarioQuery.set($event)"
                        />
                      }
                    </div>
                    @if (longer(d).length) {
                      <div class="classes">
                        @for (c of classCounts(d); track c.key) {
                          <button
                            class="chip"
                            [class.chip--on]="classFilter() === c.key"
                            (click)="toggleClass(c.key)"
                          >
                            {{ c.key }} <strong>{{ c.n }}</strong>
                          </button>
                        }
                        @if (callCount(d)) {
                          <span class="muted"
                            >{{ callCount(d) }} only through a call node</span
                          >
                        }
                      </div>
                      <div class="scn">
                        @for (s of shownScenarios(d); track s.id) {
                          <div class="srow">
                            <a
                              class="link"
                              [routerLink]="['/constructor', s.id]"
                              title="Open the scenario"
                              >{{ s.name }}</a
                            >
                            <span class="chip">{{ s.test_class }}</span>
                            @if (s.via === "call") {
                              <span
                                class="chip chip--off"
                                title="No step of this scenario reaches the service; a sub-scenario it calls does"
                                >via call</span
                              >
                            }
                            <span class="spacer"></span>
                            <small class="muted">{{
                              s.connections.join(", ")
                            }}</small>
                          </div>
                        } @empty {
                          <p class="muted">Nothing matches the filter.</p>
                        }
                      </div>
                    } @else if (d.scenarios.length) {
                      <p class="empty">
                        No scenario of several steps covers this service yet.
                        Its {{ d.scenarios.length }} request(s) above do. A
                        scenario covers it when one of its steps uses one of the
                        connections above.
                      </p>
                    } @else {
                      <p class="empty">
                        Nothing covers this service. A request or a scenario
                        covers it when a step uses one of the connections above:
                        by picking it, through a participant group, or as the
                        default of its type. Open the guide for the cases that
                        are not counted.
                      </p>
                    }
                  </div>

                  <!-- dependencies -->
                  <div class="sec">
                    <div class="sec__head">
                      <pp-icon name="branch" [size]="16" /> Dependencies
                    </div>
                    <div class="deps">
                      <span class="muted deps__l">Depends on</span>
                      @for (r of d.depends_on_services; track r.name) {
                        <button class="chip" (click)="select(r.name)">
                          {{ r.title || r.name }}
                          @if (r.lifecycle !== "active") {
                            <em>{{ r.lifecycle }}</em>
                          }
                        </button>
                      } @empty {
                        <span class="muted">nothing registered</span>
                      }
                    </div>
                    <div class="deps">
                      <span class="muted deps__l">Used by</span>
                      @for (r of d.used_by; track r.name) {
                        <button class="chip" (click)="select(r.name)">
                          {{ r.title || r.name }}
                          @if (r.lifecycle !== "active") {
                            <em>{{ r.lifecycle }}</em>
                          }
                        </button>
                      } @empty {
                        <span class="muted">no registered service</span>
                      }
                    </div>
                    @if (d.used_by.length) {
                      <app-service-impact
                        [service]="d.name"
                        [label]="d.title || d.name"
                        [unsupported]="svc.boardMissing()"
                        [revision]="d"
                        (open)="select($event)"
                      />
                    }
                  </div>
                </pp-card>
              } @else if (detailError()) {
                <p class="empty">{{ detailError() }}</p>
              } @else {
                <p class="muted pad">Loading…</p>
              }
            }
            @default {
              <div class="placeholder">
                <pp-icon name="layers" [size]="34" />
                @if (svc.services().length) {
                  <p class="muted">
                    Select a service to see its connections, the scenarios that
                    cover it and what it depends on.
                  </p>
                } @else {
                  <p class="muted">
                    Register the systems you test. Then put each connection into
                    its service: the page shows what covers every system and
                    which one nothing covers.
                  </p>
                  <pp-button
                    variant="primary"
                    size="sm"
                    icon="plus"
                    (click)="open('new')"
                    >New service</pp-button
                  >
                  <button class="linkbtn" (click)="open('import')">
                    or import many from a file
                  </button>
                }
              </div>
            }
          }
        </section>
      </div>
    </div>
  `,
  styles: [
    SERVICES_STYLES,
    `
      .banner {
        display: flex;
        align-items: center;
        gap: 8px;
        margin: 0 1.25rem 0.8rem;
        padding: 0.55rem 0.8rem;
        border: 1px solid var(--color-warning, #c78a2d);
        border-radius: 10px;
        font-size: 0.82rem;
      }
      .banner--bad {
        border-color: var(--color-danger, #c0504d);
        color: var(--color-danger, #c0504d);
      }
      .sv__body {
        display: grid;
        grid-template-columns: minmax(280px, 340px) minmax(0, 1fr);
        gap: 1rem;
        padding: 0 1.25rem 1.25rem;
        margin-top: 0.8rem;
      }
      .sv__list {
        border: 1px solid var(--color-border);
        border-radius: 12px;
        background: var(--color-card);
        overflow: auto;
        max-height: 80vh;
      }
      .search {
        display: flex;
        align-items: center;
        gap: 6px;
        padding: 0.5rem 0.75rem;
        border-bottom: 1px solid var(--color-border);
        color: var(--color-muted);
      }
      .search input {
        flex: 1;
        min-width: 0;
        border: none;
        background: none;
        color: var(--color-text);
        font: inherit;
        font-size: 0.85rem;
        outline: none;
      }
      .filters {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 6px;
        padding: 0.5rem 0.75rem;
        border-bottom: 1px solid var(--color-border);
      }
      .filters select {
        min-width: 0;
        padding: 3px 6px;
        border: 1px solid var(--color-border);
        border-radius: 8px;
        background: var(--color-bg);
        color: var(--color-text);
        font-size: 0.75rem;
      }
      .list-head {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 0.5rem 0.75rem;
        border-bottom: 1px solid var(--color-border);
        font-size: 0.78rem;
        color: var(--color-muted);
      }
      .check {
        display: inline-flex;
        align-items: center;
        gap: 4px;
      }
      .row {
        display: flex;
        width: 100%;
        padding: 0.6rem 0.75rem;
        border: none;
        border-bottom: 1px solid var(--color-border);
        background: none;
        color: inherit;
        cursor: pointer;
        text-align: left;
      }
      .row.active,
      .row:hover {
        background: var(--color-node);
      }
      .row.active {
        box-shadow: inset 2px 0 0 var(--color-brand, #4a6fa5);
      }
      .row--retired {
        opacity: 0.6;
      }
      .row__main {
        flex: 1;
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: 3px;
      }
      .row__name,
      .row__sub,
      .list-note {
        display: flex;
        align-items: center;
        gap: 6px;
        margin: 0;
        padding: 0.4rem 0.75rem;
        border-bottom: 1px solid var(--color-border);
        font-size: 0.74rem;
        line-height: 1.4;
        color: var(--color-muted);
      }
      .list-note span {
        flex: 1;
      }
      .note {
        margin: 0.4rem 0 0;
        font-size: 0.76rem;
      }
      .sec__head--wrap {
        flex-wrap: wrap;
        align-items: flex-start;
      }
      .row__gaps {
        display: inline-flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 6px;
      }
      .row__counts {
        display: inline-flex;
        flex-wrap: wrap;
        gap: 5px;
        font-size: 0.72rem;
        color: var(--color-muted);
      }
      .head-actions {
        display: inline-flex;
        align-items: center;
        flex-wrap: wrap;
        justify-content: flex-end;
        gap: 8px;
      }
      .row__sub code,
      .facts code,
      .irow__addr code {
        font-size: 0.76rem;
      }
      .pad {
        padding: 1rem;
        font-size: 0.82rem;
        line-height: 1.5;
      }
      .facts {
        display: flex;
        flex-wrap: wrap;
        gap: 6px 18px;
        font-size: 0.82rem;
      }
      .desc {
        margin: 0.7rem 0 0;
        font-size: 0.85rem;
        line-height: 1.5;
        white-space: pre-wrap;
      }
      .chips,
      .classes {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
        margin-top: 0.7rem;
      }
      .classes {
        margin: 0 0 0.5rem;
      }
      .chip--on {
        border-color: var(--color-brand, #4a6fa5);
        color: var(--color-brand, #4a6fa5);
      }
      .chip em {
        font-style: normal;
        color: var(--color-muted);
      }
      .irow {
        display: flex;
        gap: 10px;
        padding: 0.55rem 0.2rem;
        border-bottom: 1px solid var(--color-border);
      }
      .irow--off {
        opacity: 0.65;
      }
      .irow__main {
        flex: 1;
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: 4px;
      }
      .irow__name,
      .irow__addr,
      .irow__envs {
        display: inline-flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
        font-size: 0.82rem;
      }
      .scn {
        max-height: 320px;
        overflow: auto;
        border: 1px solid var(--color-border);
        border-radius: 10px;
      }
      .srow {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 0.4rem 0.7rem;
        border-bottom: 1px solid var(--color-border);
        font-size: 0.82rem;
      }
      .srow:last-child {
        border-bottom: none;
      }
      .deps {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
        margin-bottom: 6px;
        font-size: 0.82rem;
      }
      .deps__l {
        width: 84px;
      }
      .placeholder {
        display: flex;
        flex-direction: column;
        align-items: center;
        gap: 10px;
        padding: 3rem 1rem;
        border: 1px dashed var(--color-border);
        border-radius: 12px;
        color: var(--color-muted);
        text-align: center;
        max-width: 560px;
        margin: 0 auto;
        font-size: 0.85rem;
        line-height: 1.5;
      }
      .rqpane {
        display: grid;
        grid-template-columns: minmax(260px, 340px) minmax(0, 1fr);
        gap: 1.1rem;
        align-items: start;
      }
      .rqpane__coll {
        max-height: 72vh;
        overflow: auto;
      }
      .rqpane__coll app-service-requests {
        display: block;
        margin-top: -1.1rem;
      }
      @media (max-width: 1500px) {
        .rqpane {
          grid-template-columns: minmax(0, 1fr);
        }
        .rqpane__coll {
          max-height: 200px;
          padding-bottom: 0.4rem;
          border-bottom: 1px solid var(--color-border);
        }
      }
      @media (max-width: 900px) {
        .sv__body {
          grid-template-columns: minmax(0, 1fr);
        }
      }
    `,
  ],
})
export class ServicesComponent implements OnInit {
  readonly svc = inject(ServicesService);
  private readonly ui = inject(UiService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly destroyRef = inject(DestroyRef);
  private readonly form = viewChild(ServiceFormComponent);
  private readonly requestEditor = viewChild(RequestEditorComponent);

  readonly tiers = TIERS;
  readonly lifecycles = LIFECYCLES;
  readonly lifecycleTone = lifecycleTone;
  readonly tierTone = tierTone;
  readonly label = label;
  readonly gaps = gaps;
  readonly typeIcon = typeIcon;
  readonly typeLabel = typeLabel;
  readonly ago = ago;

  readonly pane = signal<Pane>("none");
  /** Name of the service in the URL (`/services/<name>`), or null. */
  readonly selected = signal<string | null>(null);
  readonly detail = signal<ServiceDetail | null>(null);
  readonly detailError = signal("");
  /** What a refused delete named, shown until the selection changes. */
  readonly deleteBlock = signal<{
    connections: string[];
    services: string[];
  } | null>(null);
  readonly guideOpen = signal(false);
  /** The request open in the editor: its scenario id, or null for a new one. */
  readonly requestId = signal<string | null>(null);
  /** For a new request: the connection it starts on. */
  readonly requestConnection = signal("");
  /** The connection whose contract is open (`?contract=`). */
  readonly contractConnection = signal("");
  readonly contractName = contractName;
  readonly coverageText = coverageText;
  readonly scenarioQuery = signal("");
  readonly classFilter = signal("");

  readonly retiredCount = computed(
    () => this.svc.services().filter((s) => s.lifecycle === "retired").length,
  );
  readonly filterOn = computed(() => filterActive(this.svc.filter()));

  ngOnInit(): void {
    this.svc.reload();
    combineLatest([this.route.paramMap, this.route.queryParamMap])
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(([p, q]) => {
        const name = p.get("name");
        // the same service with another `?request=` keeps its detail
        if (!name || name !== this.selected()) this.show(name);
        // `/services?assign=1`: the import wizard's "Assign connections"
        if (!name && q.get("assign")) this.pane.set("assign");
        this.showRequest(name ? q.get("request") : null, q.get("connection"));
        this.showContract(name ? q.get("contract") : null);
      });
  }

  /** React to `?request=`: open the editor on a stored request or on a new
   *  one, or go back to the detail. */
  /** React to `?contract=`: open the contract of a connection beside the
   *  collection, or go back to the detail. A request in the URL wins. */
  private showContract(connection: string | null): void {
    if (!connection || this.pane() === "request") {
      if (this.pane() === "contract") this.pane.set("view");
      return;
    }
    this.contractConnection.set(connection);
    this.pane.set("contract");
  }

  private showRequest(request: string | null, connection: string | null): void {
    if (!request) {
      if (this.pane() === "request") this.pane.set("view");
      return;
    }
    this.requestId.set(request === "new" ? null : request);
    this.requestConnection.set(request === "new" ? (connection ?? "") : "");
    this.pane.set("request");
  }

  /** React to the URL: load the named service, or clear the pane. */
  private show(name: string | null): void {
    this.selected.set(name);
    this.deleteBlock.set(null);
    this.scenarioQuery.set("");
    this.classFilter.set("");
    if (!name) {
      this.detail.set(null);
      if (this.pane() === "view" || this.pane() === "edit")
        this.pane.set("none");
      return;
    }
    this.pane.set("view");
    this.refreshDetail();
  }

  refreshDetail(): void {
    const name = this.selected();
    if (!name) return;
    this.svc.get(name).subscribe({
      next: (d) => {
        if (this.selected() !== name) return; // a newer selection won
        this.detail.set(d);
        this.detailError.set("");
      },
      error: (e) => {
        if (this.selected() !== name) return;
        this.detail.set(null);
        this.detailError.set(
          e?.status === 404
            ? `No service named "${name}" is registered.`
            : "The service could not be read.",
        );
      },
    });
  }

  /** True when it is safe to leave the open form. */
  private async confirmDiscard(): Promise<boolean> {
    const editor = this.requestEditor();
    if (editor?.isDirty())
      return this.ui.confirm("Discard the unsaved changes to this request?", {
        confirmLabel: "Discard",
        danger: true,
      });
    const form = this.form();
    if (!form || !form.isDirty()) return true;
    return this.ui.confirm("Discard the unsaved changes to this service?", {
      confirmLabel: "Discard",
      danger: true,
    });
  }

  /** Set when the user already agreed to discard, just before the page
   *  navigates to another service: the route guard must not ask again. */
  private agreedToLeave = false;

  /** The route's leave guard: an open form with unsaved changes asks. */
  canLeave(): Promise<boolean> | boolean {
    if (this.agreedToLeave) {
      this.agreedToLeave = false;
      return true;
    }
    return this.confirmDiscard();
  }

  // ---- the collection ---------------------------------------------------------
  private toRequest(params: Record<string, string | null>): void {
    this.router.navigate(["/services", this.selected()], {
      queryParams: params,
    });
  }
  async openRequest(id: string): Promise<void> {
    if (this.requestId() === id && this.pane() === "request") return;
    if (!(await this.confirmDiscard())) return;
    this.toRequest({ request: id });
  }
  async newRequest(connection: string): Promise<void> {
    if (!(await this.confirmDiscard())) return;
    this.toRequest({ request: "new", connection });
  }
  async closeRequest(): Promise<void> {
    if (!(await this.confirmDiscard())) return;
    this.toRequest({});
  }
  /** A request was saved, created or copied: show it under its id and read
   *  the collection again, so the list and the counts follow. */
  afterRequestSave(id: string): void {
    this.refreshDetail();
    this.svc.reload();
    if (this.requestId() !== id) this.toRequest({ request: id });
  }
  afterRequestRemove(): void {
    this.refreshDetail();
    this.svc.reload();
    this.toRequest({});
  }
  // ---- the contract of a connection --------------------------------------------
  async openContract(connection: string): Promise<void> {
    if (this.pane() === "contract" && this.contractConnection() === connection)
      return;
    if (!(await this.confirmDiscard())) return;
    this.toRequest({ contract: connection });
  }
  closeContract(): void {
    this.toRequest({});
  }
  /** A contract was uploaded or deleted, or requests were added from it:
   *  read the collection and the counts again. */
  afterContractChange(): void {
    this.refreshDetail();
    this.svc.reload();
  }
  contractInterface(d: ServiceDetail): ServiceInterface | null {
    const name = this.contractConnection();
    return d.interfaces.find((i) => i.connection === name) ?? null;
  }
  /** False for a registry older than contracts (ADR-0022 phase 4): it does
   *  not send the field, and the page then shows no contract control. */
  contractsKnown(d: ServiceDetail): boolean {
    return d.interfaces.some((i) => i.contract !== undefined);
  }

  requestTotal(d: ServiceDetail): number {
    return d.scenarios.filter((s) => s.request).length;
  }
  /** The covering scenarios that are not single requests. */
  longer(d: ServiceDetail): ServiceScenario[] {
    return d.scenarios.filter((s) => !s.request);
  }

  async select(name: string): Promise<void> {
    if (!(await this.confirmDiscard())) return;
    if (this.selected() === name) {
      if (this.pane() === "request" || this.pane() === "contract")
        this.toRequest({});
      this.pane.set("view");
      this.refreshDetail();
      return;
    }
    this.detail.set(null);
    this.agreedToLeave = true;
    this.router
      .navigate(["/services", name])
      .finally(() => (this.agreedToLeave = false));
  }

  async open(pane: "new" | "import" | "assign"): Promise<void> {
    if (!(await this.confirmDiscard())) return;
    if (pane !== "assign") {
      // a service is created in the wizard (ADR-0022 Decision 50), many of
      // them in the import wizard (Decision 58)
      this.agreedToLeave = true;
      this.router
        .navigate(["/services", "new", pane === "new" ? "wizard" : "import"])
        .finally(() => (this.agreedToLeave = false));
      return;
    }
    this.pane.set(pane);
  }

  readonly exporting = signal(false);

  /** Download every service as the file the import reads (Decision 56). */
  exportFile(): void {
    this.exporting.set(true);
    this.svc.exportFile().subscribe({
      next: (blob) => {
        this.exporting.set(false);
        saveBlob(blob, SERVICES_FILE_NAME);
        this.ui.toast(
          "success",
          `Saved as ${SERVICES_FILE_NAME}: ${this.svc.services().length} services, no builds and no connections.`,
        );
      },
      error: (e) => {
        this.exporting.set(false);
        this.ui.toast(
          "error",
          e?.status === 404
            ? "This registry is older than the export (ADR-0022 phase 6). Update scenario-service."
            : `The registry was not exported (HTTP ${e?.status ?? "?"}).`,
        );
      },
    });
  }

  closePane(): void {
    this.pane.set(this.selected() ? "view" : "none");
  }

  afterSave(name: string): void {
    if (this.selected() === name) {
      this.pane.set("view");
      this.refreshDetail();
    } else {
      this.pane.set("none");
      this.router.navigate(["/services", name]);
    }
  }

  /** The board rows of one service, one per environment. */
  statusRows(name: string): ServiceStatusRow[] {
    return this.svc.statusOf().get(name) ?? NO_STATUS;
  }

  headline(d: ServiceDetail): string {
    const requests = this.requestTotal(d);
    const parts = [
      `${d.interfaces.length} connection(s)`,
      `${requests} request(s)`,
      `${d.scenarios.length - requests} scenario(s)`,
    ];
    if (d.used_by.length) parts.push(`used by ${d.used_by.length}`);
    return parts.join(" · ");
  }

  // ---- scenarios of the open service ---------------------------------------
  classCounts(d: ServiceDetail): { key: string; n: number }[] {
    const counts = new Map<string, number>();
    for (const s of this.longer(d))
      counts.set(s.test_class, (counts.get(s.test_class) ?? 0) + 1);
    return [...counts.entries()].map(([key, n]) => ({ key, n }));
  }
  callCount(d: ServiceDetail): number {
    return this.longer(d).filter((s) => s.via === "call").length;
  }
  toggleClass(key: string): void {
    this.classFilter.set(this.classFilter() === key ? "" : key);
  }
  shownScenarios(d: ServiceDetail): ServiceScenario[] {
    const q = this.scenarioQuery().trim().toLowerCase();
    const cls = this.classFilter();
    return this.longer(d).filter(
      (s) =>
        (!cls || s.test_class === cls) &&
        (!q ||
          s.name.toLowerCase().includes(q) ||
          s.connections.some((c) => c.toLowerCase().includes(q))),
    );
  }

  // ---- delete ---------------------------------------------------------------
  async remove(d: ServiceDetail): Promise<void> {
    const ok = await this.ui.confirm(
      `Delete the service "${d.title || d.name}"? Its connections and scenarios are not touched.`,
      { confirmLabel: "Delete", danger: true },
    );
    if (!ok) return;
    this.svc.remove(d.name).subscribe({
      next: () => {
        this.ui.toast("success", `Deleted "${d.name}".`);
        this.pane.set("none");
        this.router.navigate(["/services"]);
      },
      error: (e) => {
        const detail = e?.error?.detail;
        if (e?.status === 409 && detail && typeof detail === "object") {
          this.deleteBlock.set({
            connections: detail.connections ?? [],
            services: detail.services ?? [],
          });
          this.ui.toast(
            "error",
            "Not deleted: the service is still referenced.",
          );
        } else {
          this.ui.toast(
            "error",
            describeError(e, "The service was not deleted."),
          );
        }
      },
    });
  }
}
