import { Injectable, WritableSignal, inject } from "@angular/core";
import { HttpClient } from "@angular/common/http";
import { Router } from "@angular/router";
import { Observable, catchError, of } from "rxjs";

import { RuntimeConfigService } from "../../shared/runtime-config.service";
import { UiService } from "../../shared/ui.service";
import { Connection, toAdapterConfig } from "../connection.models";
import {
  ConnectionTestResult,
  ConnectionsService,
} from "../connections.service";
import { ClaimCheckResult } from "./wizard.model";

/**
 * The server side every wizard shares (ADR-0017 decisions 4 and 6): run a
 * live test or a claim check without ever failing the page, and save the
 * ordinary connection through `ConnectionsService.save`, landing in the full
 * editor. Nothing here keeps state.
 */
@Injectable({ providedIn: "root" })
export class WizardSaveService {
  private readonly store = inject(ConnectionsService);
  private readonly ui = inject(UiService);
  private readonly router = inject(Router);
  private readonly http = inject(HttpClient);
  private readonly cfg = inject(RuntimeConfigService);

  /** Names already in the registry (for the duplicate-name check). */
  existingNames(): string[] {
    return this.store.connections().map((c) => c.name);
  }
  reload(): void {
    this.store.reload();
  }

  /** `POST /connections/test`; an unreachable orchestrator is a result too. */
  test(conn: Connection): Observable<ConnectionTestResult> {
    return this.store.test(conn).pipe(
      catchError(() =>
        of({
          ok: false,
          latency_ms: 0,
          error: "the orchestrator did not answer; is it running?",
        } as ConnectionTestResult),
      ),
    );
  }

  /** `POST /connections/claim-check` for an inbound connection (read-only). */
  claimCheck(conn: Connection): Observable<ClaimCheckResult> {
    return this.http
      .post<ClaimCheckResult>(
        `${this.cfg.runApiBase}/connections/claim-check`,
        {
          config: { ...toAdapterConfig(conn), mode: conn.mode },
        },
      )
      .pipe(
        catchError(() =>
          of({
            ok: false,
            checks: [],
            error: "the orchestrator did not answer; is it running?",
          }),
        ),
      );
  }

  /** Save and open the result in the full editor (`?edit=<name>`). */
  save(conn: Connection, saving: WritableSignal<boolean>, note = ""): void {
    saving.set(true);
    this.store.save(conn).subscribe({
      next: (saved) => {
        saving.set(false);
        const name = (saved as { name?: string })?.name || conn.name;
        this.ui.toast(
          "success",
          `Saved connection "${name}".${note ? " " + note : ""}`,
        );
        void this.router.navigate(["/connections"], {
          queryParams: { edit: name },
        });
      },
      error: (err) => {
        saving.set(false);
        const detail = err?.error?.detail;
        this.ui.toast(
          "error",
          `Not saved: ${typeof detail === "string" ? detail : err?.statusText || "request failed"}`,
        );
      },
    });
  }
}
