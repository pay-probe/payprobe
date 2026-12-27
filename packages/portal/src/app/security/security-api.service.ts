import { HttpClient } from "@angular/common/http";
import { Injectable, inject } from "@angular/core";
import { Observable } from "rxjs";

import { RuntimeConfigService } from "../shared/runtime-config.service";
import {
  AuditPage,
  AuditVerdict,
  AuthRecord,
  CheckInfo,
  EnvClass,
  Finding,
  FindingsResponse,
  Overview,
  RecordDraft,
  ScenarioInfo,
  SecurityRun,
  SecurityState,
  StopState,
} from "./security.model";

/**
 * The orchestrator's `/security/*` routes (ADR-0021). Every rule is the
 * server's: this service sends what the person asked for and returns the
 * answer or the refusal text.
 */
@Injectable({ providedIn: "root" })
export class SecurityApiService {
  private readonly http = inject(HttpClient);
  private readonly cfg = inject(RuntimeConfigService);
  /** Resolved per call so Settings → Endpoints overrides take effect live. */
  private get base(): string {
    return `${this.cfg.runApiBase}/security`;
  }

  /**
   * The connections of the registry, as stored (masked). Read to offer the
   * hosts a record would name; nothing here is sent to a target.
   */
  connections(): Observable<Record<string, unknown>[]> {
    return this.http.get<Record<string, unknown>[]>(
      `${this.cfg.scenarioApiBase}/connections`,
    );
  }

  state(): Observable<SecurityState> {
    return this.http.get<SecurityState>(`${this.base}/state`);
  }

  overview(): Observable<Overview> {
    return this.http.get<Overview>(`${this.base}/overview`);
  }

  records(): Observable<AuthRecord[]> {
    return this.http.get<AuthRecord[]>(`${this.base}/records`);
  }

  createRecord(draft: RecordDraft): Observable<AuthRecord> {
    return this.http.post<AuthRecord>(`${this.base}/records`, draft);
  }

  approveRecord(id: string): Observable<AuthRecord> {
    return this.http.post<AuthRecord>(
      `${this.base}/records/${encodeURIComponent(id)}/approve`,
      {},
    );
  }

  revokeRecord(id: string): Observable<AuthRecord> {
    return this.http.post<AuthRecord>(
      `${this.base}/records/${encodeURIComponent(id)}/revoke`,
      {},
    );
  }

  setClass(
    environment: string,
    classification: EnvClass,
    reason = "",
  ): Observable<{ name: string; classification: EnvClass }> {
    return this.http.put<{ name: string; classification: EnvClass }>(
      `${this.base}/environments/${encodeURIComponent(environment)}/classification`,
      { classification, reason },
    );
  }

  stopAll(): Observable<{ stopped: string[]; state: StopState | null }> {
    return this.http.post<{ stopped: string[]; state: StopState | null }>(
      `${this.base}/stop-all`,
      {},
    );
  }

  resume(): Observable<{ state: StopState | null }> {
    return this.http.post<{ state: StopState | null }>(
      `${this.base}/resume`,
      {},
    );
  }

  audit(limit = 100, before?: number | null): Observable<AuditPage> {
    const page = before ? `&before=${before}` : "";
    return this.http.get<AuditPage>(`${this.base}/audit?limit=${limit}${page}`);
  }

  verifyAudit(): Observable<AuditVerdict> {
    return this.http.get<AuditVerdict>(`${this.base}/audit/verify`);
  }

  // -- runs and findings (ADR-0021 phase 2) ------------------------------------

  /** Saved scenarios, to offer in the Start form. */
  scenarios(): Observable<ScenarioInfo[]> {
    return this.http.get<ScenarioInfo[]>(
      `${this.cfg.scenarioApiBase}/scenarios`,
    );
  }

  runs(): Observable<SecurityRun[]> {
    return this.http.get<SecurityRun[]>(`${this.base}/runs`);
  }

  startRun(
    recordId: string,
    scenarioIds: string[],
  ): Observable<{ run_id: string; status: string; record_id: string }> {
    return this.http.post<{
      run_id: string;
      status: string;
      record_id: string;
    }>(`${this.base}/runs`, { record_id: recordId, scenario_ids: scenarioIds });
  }

  stopRun(runId: string): Observable<SecurityRun> {
    return this.http.post<SecurityRun>(
      `${this.base}/runs/${encodeURIComponent(runId)}/stop`,
      {},
    );
  }

  checks(): Observable<{ checks: CheckInfo[] }> {
    return this.http.get<{ checks: CheckInfo[] }>(`${this.base}/checks`);
  }

  findings(
    environment?: string,
    status?: string,
  ): Observable<FindingsResponse> {
    const q: string[] = [];
    if (environment) q.push(`environment=${encodeURIComponent(environment)}`);
    if (status) q.push(`status=${encodeURIComponent(status)}`);
    const qs = q.length ? `?${q.join("&")}` : "";
    return this.http.get<FindingsResponse>(`${this.base}/findings${qs}`);
  }

  acceptFinding(
    id: string,
    reason: string,
    until: string,
  ): Observable<Finding> {
    return this.http.post<Finding>(
      `${this.base}/findings/${encodeURIComponent(id)}/accept`,
      { reason, until },
    );
  }
}
