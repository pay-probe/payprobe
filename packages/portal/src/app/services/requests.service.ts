import { HttpClient } from "@angular/common/http";
import { Injectable, inject } from "@angular/core";
import { Observable, map } from "rxjs";

import { ScenarioApiService } from "../constructor/scenario-api.service";
import { Scenario, ScenarioDraft } from "../constructor/scenario.models";
import {
  PlaygroundApiService,
  PlaygroundSample,
} from "../playground/playground-api.service";
import { RunApiService } from "../run-monitor/run-api.service";
import { EnvironmentInfo } from "../run-monitor/run.models";
import { RuntimeConfigService } from "../shared/runtime-config.service";
import { ConnectionActions, SendAnswer } from "./request.models";

/**
 * The calls behind the request editor (ADR-0022 phase 3). A request is a
 * scenario, so reading and writing one goes through the scenario API. Two
 * calls are the collection's own: what a request to a connection can be
 * (the registry) and Send (the orchestrator).
 */
@Injectable({ providedIn: "root" })
export class RequestsService {
  private readonly http = inject(HttpClient);
  private readonly cfg = inject(RuntimeConfigService);
  private readonly scenarios = inject(ScenarioApiService);
  private readonly runApi = inject(RunApiService);
  private readonly playground = inject(PlaygroundApiService);

  /** The actions a request to this connection can pick from. */
  actions(connection: string): Observable<ConnectionActions> {
    return this.http.get<ConnectionActions>(
      `${this.cfg.scenarioApiBase}/connections/${encodeURIComponent(connection)}/actions`,
    );
  }

  get(id: string): Observable<Scenario> {
    return this.scenarios.get(id);
  }

  create(doc: ScenarioDraft): Observable<Scenario> {
    return this.scenarios.create(doc, "request saved from the Services page");
  }

  update(
    id: string,
    doc: ScenarioDraft,
    baseVersion: number,
  ): Observable<Scenario> {
    return this.scenarios.update(
      id,
      doc,
      "request saved from the Services page",
      baseVersion,
    );
  }

  duplicate(id: string): Observable<Scenario> {
    return this.scenarios.duplicate(id);
  }

  remove(id: string): Observable<void> {
    return this.scenarios.delete(id);
  }

  environments(): Observable<EnvironmentInfo[]> {
    return this.runApi.environments();
  }

  /** Send the draft's one step now, under a named environment. An
   *  unreachable target is an answer (`ok: false`), not an HTTP error. */
  send(
    scenario: ScenarioDraft & { id?: string; project_id?: string },
    stepId: string,
    environment: string,
  ): Observable<SendAnswer> {
    return this.http.post<SendAnswer>(
      `${this.cfg.runApiBase}/playground/send-step`,
      { scenario, step_id: stepId, environment_name: environment },
    );
  }

  /** The Playground's ready-made samples for a connection, by its protocol
   *  family. Samples are a convenience: the caller treats an error as none. */
  samples(connection: string): Observable<PlaygroundSample[]> {
    return this.playground.targets().pipe(
      map((t) => {
        const c = (t.connections ?? []).find((x) => x.name === connection);
        return (c?.sample_family && t.samples?.wire?.[c.sample_family]) || [];
      }),
    );
  }
}
