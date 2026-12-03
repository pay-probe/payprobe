import {
  Component,
  OnInit,
  computed,
  effect,
  inject,
  signal,
  untracked,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { RouterLink } from "@angular/router";

import { ConnectionsService } from "../connections/connections.service";
import { EnvironmentsService } from "../environments/environments.service";
import { UiService } from "../shared/ui.service";
import { ButtonComponent } from "../shared/ui/button.component";
import { IconComponent } from "../shared/ui/icon.component";
import { PageHeaderComponent } from "../shared/ui/page-header.component";
import {
  KafkaCluster,
  KafkaGroup,
  KafkaService,
  KafkaTopic,
} from "./kafka.service";

type Tab = "cluster" | "topics" | "groups";

/** Kafka topic names: letters, digits, ".", "_" and "-", at most 249. */
const TOPIC_NAME = /^[A-Za-z0-9._-]{1,249}$/;

/**
 * Kafka cluster console (ADR-0015 decision 11). One page, three tabs:
 *
 * - **Cluster**: brokers, controller and topic count (read-only).
 * - **Topics**: list (under-replicated rows highlighted), create, delete.
 * - **Consumer groups**: committed offset, end offset and lag per partition.
 *
 * The cluster is the team's own and is addressed by a Kafka connection (plus
 * an optional environment whose overrides apply). PayProbe never runs it;
 * create and delete here act on that real cluster. No polling: every call is
 * an explicit Refresh, like the NATS page.
 */
@Component({
  selector: "app-kafka",
  standalone: true,
  imports: [
    FormsModule,
    RouterLink,
    PageHeaderComponent,
    ButtonComponent,
    IconComponent,
  ],
  template: `
    <pp-page-header
      subtitle="Cluster, topics and consumer-group lag of a Kafka connection (ADR-0015)"
    />

    <div class="bar">
      <label class="f">
        <span>Kafka connection</span>
        <select [(ngModel)]="selected" (ngModelChange)="onTargetChange()">
          <option value="">(pick a Kafka connection)</option>
          @for (c of kafkaConnections(); track c.name) {
            <option [value]="c.name">{{ c.name }}</option>
          }
        </select>
      </label>
      <label class="f">
        <span
          >Environment <small>(optional: applies its overrides)</small></span
        >
        <select [(ngModel)]="environment" (ngModelChange)="onTargetChange()">
          <option value="">(base connection)</option>
          @for (e of envs.environments(); track e.name) {
            <option [value]="e.name">{{ e.label || e.name }}</option>
          }
        </select>
      </label>
      <pp-button
        variant="secondary"
        icon="rotate-cw"
        [disabled]="!selected()"
        (click)="refresh()"
      >
        Refresh
      </pp-button>
    </div>

    <details class="guide" [open]="!kafkaConnections().length">
      <summary><pp-icon name="info" [size]="13" /> What this page does</summary>
      <ul>
        <li>
          Shows the Kafka cluster behind a Kafka connection: its brokers, its
          topics and the lag of its consumer groups.
        </li>
        <li>
          PayProbe never runs a Kafka broker. The connection points at the
          team's existing cluster; add one under Connections with adapter Kafka.
        </li>
        <li>
          Create and delete act on that real cluster, for every application that
          uses it. A run never deletes a topic it did not create.
        </li>
        <li>
          Groups PayProbe joins are named
          <code>payprobe.flow.&lt;flow id&gt;</code> and
          <code>payprobe.sim.&lt;simulator id&gt;</code> unless the connection
          sets <code>group_id</code>.
        </li>
      </ul>
    </details>

    @if (!kafkaConnections().length && !store.loading()) {
      <p class="muted">
        No Kafka connections yet.
        <a routerLink="/connections/kafka-wizard">Connect a cluster</a> with the
        wizard (or on the Connections page, adapter Kafka) to inspect it here.
      </p>
    }

    <div class="tabs">
      <button
        class="tab"
        [class.tab--on]="tab() === 'cluster'"
        (click)="setTab('cluster')"
      >
        <pp-icon name="server" [size]="14" /> Cluster
      </button>
      <button
        class="tab"
        [class.tab--on]="tab() === 'topics'"
        (click)="setTab('topics')"
      >
        <pp-icon name="message" [size]="14" /> Topics
      </button>
      <button
        class="tab"
        [class.tab--on]="tab() === 'groups'"
        (click)="setTab('groups')"
      >
        <pp-icon name="group" [size]="14" /> Consumer groups
      </button>
    </div>

    @if (error()) {
      <p class="err">
        <pp-icon name="alert-circle" [size]="14" /> {{ error() }}
      </p>
    }

    <!-- --------------------------------------------------------- CLUSTER -->
    @if (tab() === "cluster") {
      @if (cluster(); as c) {
        <div class="summary">
          <span class="pill" [class.pill--ok]="c.brokers.length > 0">
            {{ c.brokers.length }} brokers
          </span>
          <span class="pill">{{ c.topics }} topics</span>
          <span class="pill">controller {{ c.controller_id ?? "n/a" }}</span>
          <span class="pill">cluster id {{ c.cluster_id || "n/a" }}</span>
        </div>
        <p class="muted small">Bootstrap: {{ c.bootstrap.join(", ") }}</p>
        <table class="grid">
          <thead>
            <tr>
              <th>Node</th>
              <th>Host</th>
              <th>Port</th>
              <th>Rack</th>
              <th>Role</th>
            </tr>
          </thead>
          <tbody>
            @for (b of c.brokers; track b.node_id) {
              <tr>
                <td>{{ b.node_id }}</td>
                <td>{{ b.host }}</td>
                <td>{{ b.port }}</td>
                <td>{{ b.rack || "none" }}</td>
                <td>
                  @if (b.node_id === c.controller_id) {
                    <span class="pill pill--ok">controller</span>
                  }
                </td>
              </tr>
            } @empty {
              <tr>
                <td colspan="5" class="muted">No brokers reported.</td>
              </tr>
            }
          </tbody>
        </table>
      } @else if (selected()) {
        <p class="muted">{{ busy() ? "Loading..." : "Press Refresh." }}</p>
      } @else {
        <p class="muted">Pick a Kafka connection to see its cluster.</p>
      }
    }

    <!-- ---------------------------------------------------------- TOPICS -->
    @if (tab() === "topics") {
      <div class="newtopic">
        <label class="f grow">
          <span>Topic name</span>
          <input [(ngModel)]="newName" placeholder="pay.auth" />
        </label>
        <label class="f">
          <span>Partitions <small>(1 to 1000)</small></span>
          <input type="number" min="1" max="1000" [(ngModel)]="newPartitions" />
        </label>
        <label class="f">
          <span
            >Replication <small>(1 to 10; empty = min(3, brokers))</small></span
          >
          <input type="number" min="1" max="10" [(ngModel)]="newReplication" />
        </label>
        <label class="f">
          <span>Retention ms <small>(at least 60000; empty = 1 h)</small></span>
          <input
            type="number"
            min="60000"
            [(ngModel)]="newRetention"
            placeholder="3600000"
          />
        </label>
        <pp-button
          variant="primary"
          icon="plus"
          [disabled]="!selected() || busy()"
          (click)="createTopic()"
          >Create topic</pp-button
        >
      </div>
      <p class="muted small">
        Creates the topic on the real cluster behind the selected connection.
        Internal topics (names starting with <code>__</code>) are not listed.
      </p>
      <table class="grid">
        <thead>
          <tr>
            <th>Topic</th>
            <th>Partitions</th>
            <th>Replication</th>
            <th>Under-replicated</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          @for (t of topics(); track t.name) {
            <tr [class.row--warn]="t.under_replicated > 0">
              <td>{{ t.name }}</td>
              <td>{{ t.partitions }}</td>
              <td>{{ t.replication_factor }}</td>
              <td>
                @if (t.under_replicated > 0) {
                  <span class="pill pill--warn"
                    >{{ t.under_replicated }} partitions</span
                  >
                } @else {
                  <span class="muted">0</span>
                }
              </td>
              <td>
                <button class="danger" (click)="deleteTopic(t.name)">
                  Delete
                </button>
              </td>
            </tr>
          } @empty {
            <tr>
              <td colspan="5" class="muted">
                No topics (or no connection selected).
              </td>
            </tr>
          }
        </tbody>
      </table>
    }

    <!-- ---------------------------------------------------------- GROUPS -->
    @if (tab() === "groups") {
      <div class="bar">
        <label class="f grow">
          <span>Group prefix <small>(empty = every group)</small></span>
          <input
            [(ngModel)]="prefix"
            (keyup.enter)="refreshGroups()"
            placeholder="payprobe."
          />
        </label>
        <pp-button
          variant="secondary"
          icon="search"
          [disabled]="!selected()"
          (click)="refreshGroups()"
          >Show groups</pp-button
        >
      </div>
      @if (groups(); as g) {
        @if (g.truncated) {
          <p class="hint">
            <pp-icon name="alert-circle" [size]="13" />
            Showing the first {{ g.groups.length }} matching groups (at most 50
            per call; the cluster has {{ g.total }} groups in all). Narrow the
            prefix to see the rest.
          </p>
        }
        <table class="grid">
          <thead>
            <tr>
              <th>Group</th>
              <th>Partitions</th>
              <th>Total lag</th>
            </tr>
          </thead>
          <tbody>
            @for (grp of g.groups; track grp.group_id) {
              <tr class="clickable" (click)="toggleGroup(grp.group_id)">
                <td>
                  <span class="caret">{{
                    openGroups().has(grp.group_id) ? "v" : ">"
                  }}</span>
                  {{ grp.group_id }}
                </td>
                <td>{{ grp.partitions.length }}</td>
                <td>
                  <span class="pill" [class.pill--warn]="grp.lag > 0">{{
                    grp.lag
                  }}</span>
                </td>
              </tr>
              @if (openGroups().has(grp.group_id)) {
                <tr class="sub">
                  <td colspan="3">
                    @if (grp.partitions.length) {
                      <table class="grid inner">
                        <thead>
                          <tr>
                            <th>Topic</th>
                            <th>Partition</th>
                            <th>Committed</th>
                            <th>End</th>
                            <th>Lag</th>
                          </tr>
                        </thead>
                        <tbody>
                          @for (
                            p of grp.partitions;
                            track p.topic + ":" + p.partition
                          ) {
                            <tr>
                              <td>{{ p.topic }}</td>
                              <td>{{ p.partition }}</td>
                              <td>{{ p.committed ?? "n/a" }}</td>
                              <td>{{ p.end ?? "n/a" }}</td>
                              <td>{{ p.lag ?? "n/a" }}</td>
                            </tr>
                          }
                        </tbody>
                      </table>
                    } @else {
                      <span class="muted">No committed offsets.</span>
                    }
                  </td>
                </tr>
              }
            } @empty {
              <tr>
                <td colspan="3" class="muted">
                  No consumer groups match this prefix.
                </td>
              </tr>
            }
          </tbody>
        </table>
      } @else if (selected()) {
        <p class="muted">Press Show groups to list consumer groups and lag.</p>
      } @else {
        <p class="muted">Pick a Kafka connection to see its consumer groups.</p>
      }
    }
  `,
  styles: [
    `
      .bar {
        display: flex;
        gap: 12px;
        align-items: flex-end;
        margin: 12px 0;
        flex-wrap: wrap;
      }
      .f {
        display: flex;
        flex-direction: column;
        gap: 4px;
      }
      .f.grow {
        flex: 1;
        min-width: 200px;
      }
      .f span {
        font-size: 12px;
        color: var(--pp-text-muted);
      }
      .f select,
      .f input {
        padding: 6px 8px;
        border: 1px solid var(--pp-border);
        border-radius: 6px;
        background: var(--pp-surface);
        color: var(--pp-text);
      }
      .tabs {
        display: flex;
        gap: 4px;
        border-bottom: 1px solid var(--pp-border);
        margin-bottom: 12px;
      }
      .tab {
        display: flex;
        gap: 6px;
        align-items: center;
        padding: 8px 14px;
        background: none;
        border: none;
        color: var(--pp-text-muted);
        cursor: pointer;
        border-bottom: 2px solid transparent;
      }
      .tab--on {
        color: var(--pp-text);
        border-bottom-color: var(--pp-primary);
      }
      .grid {
        width: 100%;
        border-collapse: collapse;
      }
      .grid th,
      .grid td {
        text-align: left;
        padding: 8px 10px;
        border-bottom: 1px solid var(--pp-border);
        font-size: 13px;
      }
      .grid th {
        color: var(--pp-text-muted);
        font-weight: 600;
      }
      .grid.inner th,
      .grid.inner td {
        padding: 4px 8px;
        font-size: 12px;
      }
      .row--warn td {
        background: rgba(234, 179, 8, 0.1);
      }
      .clickable {
        cursor: pointer;
      }
      .caret {
        display: inline-block;
        width: 14px;
        color: var(--pp-text-muted);
        font-family: monospace;
      }
      .summary {
        display: flex;
        gap: 8px;
        margin-bottom: 12px;
        flex-wrap: wrap;
      }
      .pill {
        padding: 3px 10px;
        border-radius: 999px;
        font-size: 12px;
        background: var(--pp-surface-2);
      }
      .pill--ok {
        background: rgba(34, 197, 94, 0.15);
        color: #16a34a;
      }
      .pill--warn {
        background: rgba(234, 179, 8, 0.15);
        color: #ca8a04;
      }
      .newtopic {
        display: flex;
        gap: 8px;
        align-items: flex-end;
        margin-bottom: 8px;
        flex-wrap: wrap;
      }
      .newtopic .f input {
        min-width: 120px;
      }
      .danger {
        background: none;
        border: 1px solid var(--pp-border);
        border-radius: 6px;
        color: #ef4444;
        cursor: pointer;
        padding: 4px 10px;
      }
      .sub td {
        background: var(--pp-surface-2);
      }
      .muted {
        color: var(--pp-text-muted);
      }
      .small {
        font-size: 12px;
        margin: 0 0 12px;
      }
      .err {
        color: #ef4444;
        display: flex;
        gap: 6px;
        align-items: center;
        white-space: pre-wrap;
      }
      .hint {
        display: flex;
        gap: 6px;
        align-items: baseline;
        flex-wrap: wrap;
        font-size: 12px;
        color: var(--pp-text-muted);
        margin: 0 0 12px;
      }
      code {
        background: var(--pp-surface-2);
        padding: 1px 5px;
        border-radius: 4px;
      }
      .guide {
        border: 1px solid var(--pp-border);
        border-radius: 8px;
        padding: 8px 12px;
        margin: 0 0 12px;
        font-size: 12px;
        color: var(--pp-text-muted);
      }
      .guide summary {
        cursor: pointer;
        display: flex;
        gap: 6px;
        align-items: center;
        color: var(--pp-text);
      }
      .guide ul {
        margin: 8px 0 0;
        padding-left: 18px;
      }
      .guide li {
        margin: 2px 0;
      }
    `,
  ],
})
export class KafkaComponent implements OnInit {
  private readonly api = inject(KafkaService);
  private readonly ui = inject(UiService);
  readonly store = inject(ConnectionsService);
  readonly envs = inject(EnvironmentsService);

  readonly tab = signal<Tab>("cluster");
  readonly selected = signal("");
  readonly environment = signal("");
  readonly cluster = signal<KafkaCluster | null>(null);
  readonly topics = signal<KafkaTopic[]>([]);
  readonly groups = signal<{
    groups: KafkaGroup[];
    truncated: boolean;
    total: number;
  } | null>(null);
  readonly openGroups = signal<Set<string>>(new Set());
  readonly error = signal("");
  readonly busy = signal(false);

  readonly prefix = signal("payprobe.");
  readonly newName = signal("");
  readonly newPartitions = signal<number | null>(3);
  readonly newReplication = signal<number | null>(null);
  readonly newRetention = signal<number | null>(null);

  /** Kafka connections from the shared connections store. */
  readonly kafkaConnections = computed(() =>
    this.store.connections().filter((c) => c.adapter === "kafka"),
  );

  private autoPicked = false;

  constructor() {
    // Pick the first Kafka connection once the store has loaded, so the page
    // shows a cluster without any clicks (only once: clearing the picker
    // afterwards is respected).
    effect(() => {
      const list = this.kafkaConnections();
      if (this.autoPicked || !list.length) return;
      this.autoPicked = true;
      untracked(() => {
        if (!this.selected()) {
          this.selected.set(list[0].name);
          this.refresh();
        }
      });
    });
  }

  ngOnInit(): void {
    this.store.reload();
    this.envs.reload();
  }

  private env(): string | undefined {
    return this.environment() || undefined;
  }

  setTab(t: Tab): void {
    this.tab.set(t);
    this.refresh();
  }

  /** A new connection or environment: drop what the old one showed. */
  onTargetChange(): void {
    this.cluster.set(null);
    this.topics.set([]);
    this.groups.set(null);
    this.refresh();
  }

  /** Reload the current tab for the selected connection. */
  refresh(): void {
    this.error.set("");
    if (!this.selected()) {
      this.cluster.set(null);
      this.topics.set([]);
      this.groups.set(null);
      return;
    }
    if (this.tab() === "cluster") this.refreshCluster();
    else if (this.tab() === "topics") this.refreshTopics();
    else this.refreshGroups();
  }

  refreshCluster(): void {
    const conn = this.selected();
    if (!conn) return;
    this.busy.set(true);
    this.api.cluster(conn, this.env()).subscribe({
      next: (c) => {
        this.busy.set(false);
        this.cluster.set(c);
      },
      error: (e) => {
        this.busy.set(false);
        this.cluster.set(null);
        this.error.set(this.msg(e));
      },
    });
  }

  refreshTopics(): void {
    const conn = this.selected();
    if (!conn) return;
    this.busy.set(true);
    this.api.topics(conn, this.env()).subscribe({
      next: (r) => {
        this.busy.set(false);
        this.topics.set(r.topics);
      },
      error: (e) => {
        this.busy.set(false);
        this.topics.set([]);
        this.error.set(this.msg(e));
      },
    });
  }

  refreshGroups(): void {
    const conn = this.selected();
    if (!conn) return;
    this.error.set("");
    this.busy.set(true);
    this.api.groups(conn, this.prefix().trim(), this.env()).subscribe({
      next: (g) => {
        this.busy.set(false);
        this.groups.set(g);
        this.openGroups.set(new Set());
      },
      error: (e) => {
        this.busy.set(false);
        this.groups.set(null);
        this.error.set(this.msg(e));
      },
    });
  }

  toggleGroup(id: string): void {
    const next = new Set(this.openGroups());
    if (next.has(id)) next.delete(id);
    else next.add(id);
    this.openGroups.set(next);
  }

  /** Client-side checks mirror the orchestrator's limits, so a bad value is
   *  named here instead of coming back as a 422. */
  private createError(): string {
    const name = this.newName().trim();
    if (!TOPIC_NAME.test(name))
      return "Topic name: 1 to 249 characters of letters, digits, '.', '_' or '-'.";
    if (name === "." || name === "..")
      return "Topic name cannot be '.' or '..'.";
    const p = this.newPartitions();
    if (p === null || !Number.isInteger(p) || p < 1 || p > 1000)
      return "Partitions must be a whole number from 1 to 1000.";
    const rf = this.newReplication();
    if (rf !== null && (!Number.isInteger(rf) || rf < 1 || rf > 10))
      return "Replication factor must be a whole number from 1 to 10 (or empty).";
    const ret = this.newRetention();
    if (ret !== null && (!Number.isInteger(ret) || ret < 60000))
      return "Retention must be at least 60000 ms (or empty for 1 h).";
    return "";
  }

  createTopic(): void {
    const conn = this.selected();
    if (!conn) return;
    const problem = this.createError();
    if (problem) {
      this.ui.toast("error", problem);
      return;
    }
    const rf = this.newReplication();
    const ret = this.newRetention();
    this.busy.set(true);
    this.api
      .createTopic({
        connection: conn,
        ...(this.env() ? { environment: this.env() } : {}),
        name: this.newName().trim(),
        partitions: this.newPartitions() ?? 3,
        ...(rf !== null ? { replication_factor: rf } : {}),
        ...(ret !== null ? { retention_ms: ret } : {}),
      })
      .subscribe({
        next: (t) => {
          this.busy.set(false);
          this.ui.toast(
            "success",
            `Topic ${t.name} created: ${t.partitions} partitions, replication ${t.replication_factor}, retention ${t.retention_ms} ms.`,
          );
          this.newName.set("");
          this.refreshTopics();
        },
        error: (e) => {
          this.busy.set(false);
          this.ui.toast("error", this.msg(e));
        },
      });
  }

  async deleteTopic(name: string): Promise<void> {
    const conn = this.selected();
    if (!conn) return;
    const ok = await this.ui.confirm(
      `Delete topic "${name}" on the cluster behind connection "${conn}"? ` +
        "Every message in it is deleted, for every application that reads it. " +
        "This cannot be undone.",
      { title: "Delete topic", confirmLabel: "Delete topic", danger: true },
    );
    if (!ok) return;
    this.api.deleteTopic(name, conn, this.env()).subscribe({
      next: () => {
        this.ui.toast("success", `Topic ${name} deleted.`);
        this.refreshTopics();
      },
      error: (e) => this.ui.toast("error", this.msg(e)),
    });
  }

  /** The API's `detail` as plain text: a string for 400 / 404 / 500 / 502,
   *  a list of field errors for a 422. */
  private msg(e: unknown): string {
    const err = e as {
      status?: number;
      error?: { detail?: unknown } | string;
      message?: string;
    };
    const body = err?.error;
    const detail =
      body && typeof body === "object"
        ? (body as { detail?: unknown }).detail
        : body;
    // a proxy error page (HTML) is noise: fall through to the status text
    if (
      typeof detail === "string" &&
      detail &&
      !detail.trimStart().startsWith("<")
    )
      return detail;
    if (Array.isArray(detail))
      return detail
        .map((d) => {
          const item = d as { loc?: unknown[]; msg?: string };
          const where = Array.isArray(item.loc)
            ? item.loc.filter((x) => x !== "body").join(".")
            : "";
          return where ? `${where}: ${item.msg ?? ""}` : String(item.msg ?? d);
        })
        .join("; ");
    if (err?.status === 0)
      return "The orchestrator is not reachable (is it running?).";
    return err?.message || "request failed";
  }
}
