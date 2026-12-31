import { HttpClient } from "@angular/common/http";
import { Injectable, computed, inject, signal } from "@angular/core";
import { Observable, catchError, map, of, switchMap, tap } from "rxjs";

import { ConnectionUsage, readUsage } from "./connection-usage.model";
import { RuntimeConfigService } from "../shared/runtime-config.service";
import {
  Connection,
  fromAdapterConfig,
  toAdapterConfig,
} from "./connection.models";

/** A stored connection doc: the worker-shaped adapter config plus its name. */
type StoredConnection = Record<string, unknown> & { name: string };

/** Server-persisted adapter connections (scenario-service `/connections`).
 *
 * Stored in the scenario-service alongside message formats, tables and
 * scenarios — not the browser. `connections` is a local cache kept in sync by
 * `reload()`; mutations hit the API then refresh the cache.
 */
/** What `POST /connections/test` answers. `detail` and `kafka` are set for a
 *  Kafka connection (ADR-0015 #18): brokers, partitions per named topic (null =
 *  missing), topics `create_topics` will make, and, on request, the cluster's
 *  topic names. */
export interface ConnectionTestResult {
  ok: boolean;
  latency_ms: number;
  error: string | null;
  detail?: string;
  /** What the health check did (TCP: mode, the frame sent, the reply;
   *  payShield: the NC error code, LMK check value and firmware). */
  health?: {
    mode?: string | null;
    healthy?: boolean;
    error?: string | null;
    sent?: { bytes: number; hex: string; source?: string } | null;
    reply?: { bytes: number; hex: string };
    elapsed_ms?: number;
    error_code?: string;
    lmk_check?: string;
    firmware?: string;
    detail?: string;
  };
  /** TCP only: the socket's journal, oldest first. */
  wire?: WireEvent[];
  kafka?: {
    brokers: number;
    cluster_id?: string | null;
    topics: Record<string, number | null>;
    will_create: string[];
    topic_names?: string[];
    topic_names_truncated?: boolean;
    /** codec avro only (ADR-0016): the registry and each topic's value subject. */
    registry?: KafkaRegistryResult;
  };
}

/** One open / tx / rx / close / error on a probed TCP socket, with the
 *  first bytes as hex (`worker.adapters.tcp.WireJournal`). */
export interface WireEvent {
  t_ms: number;
  dir: "open" | "tx" | "rx" | "close" | "error";
  bytes: number;
  hex: string;
  note: string;
}

export interface KafkaRegistryResult {
  url: string | null;
  /** Set when the registry could not be asked at all (unreachable, bad config). */
  error?: string;
  subjects?: Record<
    string,
    { subject: string | null; schema_id: number | null; error?: string }
  >;
}

@Injectable({ providedIn: "root" })
export class ConnectionsService {
  private readonly http = inject(HttpClient);
  private readonly cfg = inject(RuntimeConfigService);
  /** Resolved per call so Settings → Endpoints overrides take effect live. */
  private get base(): string {
    return this.cfg.scenarioApiBase;
  }

  readonly connections = signal<Connection[]>([]);
  readonly loading = signal(false);

  /** The worker-shaped `{ "adapters": { ... } }` block for all connections. */
  readonly adaptersJson = computed(() => {
    const map: Record<string, unknown> = {};
    for (const c of this.connections()) {
      if (c.name) map[c.name] = toAdapterConfig(c);
    }
    return JSON.stringify({ adapters: map }, null, 2);
  });

  /** Read the connections now and answer them, for a caller that is about
   *  to write one back: a save sends the whole document, so a copy read
   *  earlier would undo what somebody changed in between. */
  fresh(): Observable<Connection[]> {
    return this.http.get<StoredConnection[]>(`${this.base}/connections`).pipe(
      map((list) => list.map((d) => fromAdapterConfig(d.name, d))),
      tap((list) => this.connections.set(list)),
    );
  }

  reload(): void {
    this.loading.set(true);
    this.http.get<StoredConnection[]>(`${this.base}/connections`).subscribe({
      next: (list) => {
        // stored docs are worker-shaped; parse back into the editable form model
        this.connections.set(list.map((d) => fromAdapterConfig(d.name, d)));
        this.loading.set(false);
      },
      error: () => this.loading.set(false),
    });
  }

  /** Upsert a connection. A rename drops the old record, then PUTs the new.
   *  The body is the worker-shaped adapter config (the canonical stored form,
   *  which carries every stored key the form has no field for, see
   *  {@link Connection.extra} — the PUT replaces the whole record, so anything
   *  left out here is gone) plus ``environment_overrides`` metadata
   *  (per-environment parameter overrides, kept out of the adapter config
   *  itself so the base never carries them — the orchestrator merges the
   *  active environment's override at run time). */
  save(conn: Connection, originalName?: string): Observable<StoredConnection> {
    const body: Record<string, unknown> = {
      ...toAdapterConfig(conn),
      environment_overrides: conn.environmentOverrides ?? {},
      // One port for both directions: `port` (emitted by toAdapterConfig) is the
      // dial port when outbound and the bind port when inbound. `listen_port` is
      // no longer written (the backend folds any legacy value into `port`).
      mode: conn.mode ?? "outbound",
      disabled: conn.disabled === true,
      default: conn.default === true,
    };
    if (conn.description?.trim()) body["description"] = conn.description.trim();
    // ADR-0022: the service this connection belongs to. Left out when empty,
    // so the record carries no membership.
    if (conn.service?.trim()) body["service"] = conn.service.trim();
    const put = () =>
      this.http.put<StoredConnection>(
        `${this.base}/connections/${encodeURIComponent(conn.name)}`,
        body,
      );
    // A rename writes the new name first and deletes the old one last. The
    // form holds masks, not secrets (ADR-0021): the registry resolves a mask
    // against the secrets it stores, so the old record has to be there when
    // the new one is written. A refused write then leaves the old record
    // as it was.
    const op =
      originalName && originalName !== conn.name
        ? put().pipe(
            switchMap((saved) =>
              this.http
                .delete<void>(
                  `${this.base}/connections/${encodeURIComponent(originalName)}`,
                )
                .pipe(map(() => saved)),
            ),
          )
        : put();
    return op.pipe(tap(() => this.reload()));
  }

  /** Which scenarios reach a connection (`GET /connections/{name}/usage`,
   *  ADR-0022), read before a delete or a rename is confirmed. Null when the
   *  registry did not answer with the usage of this connection: the caller
   *  shows "could not check", never "unused". */
  usage(name: string): Observable<ConnectionUsage | null> {
    return this.http
      .get<unknown>(
        `${this.base}/connections/${encodeURIComponent(name)}/usage`,
      )
      .pipe(
        map((body) => readUsage(name, body)),
        catchError(() => of(null)),
      );
  }

  remove(name: string): Observable<void> {
    return this.http
      .delete<void>(`${this.base}/connections/${encodeURIComponent(name)}`)
      .pipe(tap(() => this.reload()));
  }

  /** Toggle a connection's disabled flag (out of / back into group rotation).
   *  Returns null if the connection isn't cached. */
  setDisabled(
    name: string,
    disabled: boolean,
  ): Observable<StoredConnection> | null {
    const conn = this.connections().find((c) => c.name === name);
    if (!conn) return null;
    return this.save({ ...conn, disabled });
  }

  /** Set (or clear) a connection's parameter overrides for one environment and
   *  persist. Lets the Environments page edit the same overrides the
   *  Connections page owns (one source of truth). An empty/blank override map
   *  removes the environment's entry. Returns null if the connection isn't
   *  cached. */
  setEnvironmentOverride(
    connName: string,
    envName: string,
    overrides: Record<string, unknown>,
  ): Observable<StoredConnection> | null {
    const conn = this.connections().find((c) => c.name === connName);
    if (!conn) return null;
    const next = { ...(conn.environmentOverrides ?? {}) };
    if (overrides && Object.keys(overrides).length) next[envName] = overrides;
    else delete next[envName];
    return this.save({ ...conn, environmentOverrides: next });
  }

  /** Probe a connection live (opens the socket + signs on). Hits the
   *  orchestrator, which owns the worker adapter. Never persists. A Kafka
   *  test is read-only (metadata + topic existence, never creates a topic);
   *  `listTopics` also returns the cluster's topic names for a picker. */
  test(
    conn: Connection,
    opts: { listTopics?: boolean } = {},
  ): Observable<ConnectionTestResult> {
    return this.http.post<ConnectionTestResult>(
      `${this.cfg.runApiBase}/connections/test`,
      {
        config: toAdapterConfig(conn),
        ...(opts.listTopics ? { list_topics: true } : {}),
      },
    );
  }

  nameExists(name: string, exclude?: string): boolean {
    return this.connections().some(
      (c) => c.name === name && c.name !== exclude,
    );
  }
}
