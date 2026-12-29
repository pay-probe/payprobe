import { HttpClient } from "@angular/common/http";
import { Injectable, computed, inject, signal } from "@angular/core";
import { Observable, map, tap } from "rxjs";

import { RuntimeConfigService } from "../shared/runtime-config.service";
import { ImportResult, OnConflict } from "./service-import.model";
import {
  ListFilter,
  ServiceBody,
  ServiceBuild,
  ServiceDetail,
  ServiceImpact,
  ServiceList,
  ServiceRecord,
  ServiceStatusRow,
  applyFilter,
  blankFilter,
  statusByService,
} from "./service.models";

/**
 * The service registry (scenario-service `/services`, ADR-0022).
 *
 * `list` is a local cache kept in sync by `reload()`; writes hit the API and
 * then refresh it. The list filter lives here, in the root injector, so it
 * survives leaving the page and coming back.
 *
 * The status board comes from the orchestrator (`/services/status`,
 * Decision 15), a different service. It is read on its own: the list shows
 * without it when the orchestrator does not answer.
 */
@Injectable({ providedIn: "root" })
export class ServicesService {
  private readonly http = inject(HttpClient);
  private readonly cfg = inject(RuntimeConfigService);

  /** Resolved per call so Settings → Endpoints overrides take effect live. */
  private get base(): string {
    return `${this.cfg.scenarioApiBase}/services`;
  }

  readonly list = signal<ServiceList | null>(null);
  readonly loading = signal(false);
  /** Why the last list read failed, or "". */
  readonly error = signal("");

  /** The status board, or null until the orchestrator has answered once. */
  readonly board = signal<ServiceStatusRow[] | null>(null);
  /** Why the last board read failed, or "". */
  readonly boardError = signal("");
  /** True when the orchestrator has no board route: it is older than
   *  ADR-0022 phase 2 and would ignore `service` on a run request. */
  readonly boardMissing = signal(false);
  /** Service name to its rows, one per environment. */
  readonly statusOf = computed(() => statusByService(this.board() ?? []));

  readonly filter = signal<ListFilter>(blankFilter());
  readonly services = computed(() => this.list()?.services ?? []);
  readonly filtered = computed(() =>
    applyFilter(this.services(), this.filter()),
  );
  /** Names of every registered service, for pickers. */
  readonly names = computed(() => this.services().map((s) => s.name));

  patchFilter(patch: Partial<ListFilter>): void {
    this.filter.update((f) => ({ ...f, ...patch }));
  }
  clearFilter(): void {
    this.filter.update((f) => ({
      ...blankFilter(),
      showRetired: f.showRetired,
    }));
  }

  reload(): void {
    this.reloadBoard();
    this.loading.set(true);
    this.http.get<ServiceList>(this.base).subscribe({
      next: (l) => {
        this.list.set(l);
        this.error.set("");
        this.loading.set(false);
      },
      error: (e) => {
        this.error.set(
          e?.status === 0
            ? "The scenario service did not answer."
            : `The service list could not be read (HTTP ${e?.status ?? "?"}).`,
        );
        this.loading.set(false);
      },
    });
  }

  reloadBoard(): void {
    this.http
      .get<ServiceStatusRow[]>(`${this.cfg.runApiBase}/services/status`)
      .subscribe({
        next: (rows) => {
          this.board.set(Array.isArray(rows) ? rows : []);
          this.boardError.set("");
          this.boardMissing.set(false);
        },
        error: (e) => {
          // keep the rows already shown: a failed refresh hides nothing
          this.boardMissing.set(e?.status === 404);
          this.boardError.set(
            e?.status === 0
              ? "The orchestrator did not answer."
              : e?.status === 404
                ? "This orchestrator has no status board (it is older than the page)."
                : `The status board could not be read (HTTP ${e?.status ?? "?"}).`,
          );
        },
      });
  }

  get(name: string): Observable<ServiceDetail> {
    return this.http.get<ServiceDetail>(
      `${this.base}/${encodeURIComponent(name)}`,
    );
  }

  create(name: string, body: ServiceBody): Observable<ServiceRecord> {
    return this.http
      .post<ServiceRecord>(this.base, { name, ...body })
      .pipe(tap(() => this.reload()));
  }

  save(name: string, body: ServiceBody): Observable<ServiceRecord> {
    return this.http
      .put<ServiceRecord>(`${this.base}/${encodeURIComponent(name)}`, body)
      .pipe(tap(() => this.reload()));
  }

  /** "This service changed, what do I run" (Decision 46). A registry older
   *  than phase 5 answers 404. */
  impact(name: string): Observable<ServiceImpact> {
    return this.http.get<ServiceImpact>(
      `${this.base}/${encodeURIComponent(name)}/impact`,
    );
  }

  /** Declare the build deployed in one registered environment (Decision 43). */
  setBuild(
    name: string,
    environment: string,
    body: { version: string; source: string },
  ): Observable<ServiceBuild> {
    return this.http
      .put<ServiceBuild>(this.buildUrl(name, environment), body)
      .pipe(tap(() => this.reload()));
  }

  deleteBuild(name: string, environment: string): Observable<void> {
    return this.http
      .delete<void>(this.buildUrl(name, environment))
      .pipe(tap(() => this.reload()));
  }

  private buildUrl(name: string, environment: string): string {
    return `${this.base}/${encodeURIComponent(name)}/builds/${encodeURIComponent(environment)}`;
  }

  /** The names of the registry's environments: a build is declared for one
   *  of these (bundled environments are not in the registry). */
  registryEnvironments(): Observable<string[]> {
    return this.http
      .get<{ name: string }[]>(`${this.cfg.scenarioApiBase}/environments`)
      .pipe(map((list) => (list ?? []).map((e) => e.name).sort()));
  }

  /**
   * Plan the import of a services file, or write it with `apply` (Decision
   * 52). The body is the file's text as it is. A blocked apply answers 409
   * or 422 with the plan in `detail`; a registry older than phase 6 answers
   * 405.
   */
  importFile(
    text: string,
    onConflict: OnConflict,
    apply: boolean,
  ): Observable<ImportResult> {
    return this.http
      .post<ImportResult>(`${this.base}/import`, text, {
        headers: { "Content-Type": "application/json" },
        params: { on_conflict: onConflict, apply: String(apply) },
      })
      .pipe(tap((r) => r.applied && this.reload()));
  }

  /** Every service as the file the import reads (Decision 56). */
  exportFile(): Observable<Blob> {
    return this.http.get(`${this.cfg.scenarioApiBase}/export/services`, {
      responseType: "blob",
    });
  }

  remove(name: string): Observable<void> {
    return this.http
      .delete<void>(`${this.base}/${encodeURIComponent(name)}`)
      .pipe(tap(() => this.reload()));
  }
}
