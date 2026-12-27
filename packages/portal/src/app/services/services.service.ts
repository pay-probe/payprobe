import { HttpClient } from "@angular/common/http";
import { Injectable, computed, inject, signal } from "@angular/core";
import { Observable, tap } from "rxjs";

import { RuntimeConfigService } from "../shared/runtime-config.service";
import {
  ListFilter,
  ServiceDetail,
  ServiceList,
  ServiceRecord,
  applyFilter,
  blankFilter,
} from "./service.models";

/**
 * The service registry (scenario-service `/services`, ADR-0022).
 *
 * `list` is a local cache kept in sync by `reload()`; writes hit the API and
 * then refresh it. The list filter lives here, in the root injector, so it
 * survives leaving the page and coming back.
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

  get(name: string): Observable<ServiceDetail> {
    return this.http.get<ServiceDetail>(
      `${this.base}/${encodeURIComponent(name)}`,
    );
  }

  create(
    name: string,
    body: Omit<ServiceRecord, "name">,
  ): Observable<ServiceRecord> {
    return this.http
      .post<ServiceRecord>(this.base, { name, ...body })
      .pipe(tap(() => this.reload()));
  }

  save(
    name: string,
    body: Omit<ServiceRecord, "name">,
  ): Observable<ServiceRecord> {
    return this.http
      .put<ServiceRecord>(`${this.base}/${encodeURIComponent(name)}`, body)
      .pipe(tap(() => this.reload()));
  }

  remove(name: string): Observable<void> {
    return this.http
      .delete<void>(`${this.base}/${encodeURIComponent(name)}`)
      .pipe(tap(() => this.reload()));
  }
}
