import { HttpClient } from "@angular/common/http";
import { Injectable, inject, signal } from "@angular/core";
import { firstValueFrom } from "rxjs";

import { RuntimeConfigService } from "./runtime-config.service";

/** The optional parts of the platform, as `GET /modules` answers them. */
export type ModuleFlags = Record<string, boolean>;

/**
 * Which optional modules this installation has switched on (ADR-0021
 * Decision 22). The orchestrator answers from its settings and probes
 * nothing, so one read per session is enough.
 *
 * The sidenav draws a menu group only for a module that is on, and the route
 * guard waits for the same answer. Both are for clarity: the server answers
 * 404 on every route of a module that is off.
 */
@Injectable({ providedIn: "root" })
export class ModulesService {
  private readonly http = inject(HttpClient);
  private readonly cfg = inject(RuntimeConfigService);
  private pending: Promise<ModuleFlags> | null = null;

  /** `null` until the first answer. A module that is not listed is off. */
  readonly flags = signal<ModuleFlags | null>(null);

  /** The flags, read once. A failed read is not kept: the next call asks again. */
  load(): Promise<ModuleFlags> {
    if (!this.pending) {
      this.pending = firstValueFrom(
        this.http.get<ModuleFlags>(`${this.cfg.runApiBase}/modules`),
      )
        .then((flags) => {
          this.flags.set(flags ?? {});
          return flags ?? {};
        })
        .catch(() => {
          this.pending = null;
          return {};
        });
    }
    return this.pending;
  }

  /**
   * Read again and keep the last answer until the new one arrives, so the
   * menu does not blink. False when the orchestrator did not answer.
   */
  async refresh(): Promise<boolean> {
    try {
      const flags =
        (await firstValueFrom(
          this.http.get<ModuleFlags>(`${this.cfg.runApiBase}/modules`),
        )) ?? {};
      this.flags.set(flags);
      this.pending = Promise.resolve(flags);
      return true;
    } catch {
      return false;
    }
  }

  /** Forget the answer (another user signed in, or the endpoint changed). */
  reset(): void {
    this.pending = null;
    this.flags.set(null);
  }

  enabled(name: string): boolean {
    return this.flags()?.[name] === true;
  }
}
