import { HttpClient } from "@angular/common/http";
import { Injectable, inject } from "@angular/core";
import { Observable } from "rxjs";

import { RuntimeConfigService } from "../shared/runtime-config.service";
import {
  AddedRequests,
  ContractUploaded,
  ContractView,
} from "./contract.models";

/**
 * The contract of a connection (scenario-service, ADR-0022 phase 4). A
 * contract is uploaded as the raw text of an OpenAPI 3 file: the browser
 * reads the file, the registry never fetches one.
 */
@Injectable({ providedIn: "root" })
export class ContractsService {
  private readonly http = inject(HttpClient);
  private readonly cfg = inject(RuntimeConfigService);

  private url(connection: string): string {
    return `${this.cfg.scenarioApiBase}/connections/${encodeURIComponent(connection)}/contract`;
  }

  get(connection: string): Observable<ContractView> {
    return this.http.get<ContractView>(this.url(connection));
  }

  /** Upload the text of an OpenAPI 3 file (JSON or YAML). It replaces an
   *  earlier contract of the connection. */
  upload(
    connection: string,
    text: string,
    fileName: string,
  ): Observable<ContractUploaded> {
    return this.http.put<ContractUploaded>(this.url(connection), text, {
      params: { file_name: fileName },
      headers: { "Content-Type": "text/plain" },
    });
  }

  remove(connection: string): Observable<void> {
    return this.http.delete<void>(this.url(connection));
  }

  /** Add operations to the collection: the named actions the connection
   *  lacks and one request each. One call creates 200 requests at most and
   *  answers how many `remaining`. */
  add(
    connection: string,
    pick: { operations: string[] } | { all: true },
  ): Observable<AddedRequests> {
    return this.http.post<AddedRequests>(
      `${this.url(connection)}/requests`,
      pick,
    );
  }
}
