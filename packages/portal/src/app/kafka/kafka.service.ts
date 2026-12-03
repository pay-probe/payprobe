import { HttpClient, HttpParams } from "@angular/common/http";
import { Injectable, inject } from "@angular/core";
import { Observable } from "rxjs";

import { RuntimeConfigService } from "../shared/runtime-config.service";

/** One broker of the cluster (from the bootstrap metadata). */
export interface KafkaBroker {
  node_id: number;
  host: string;
  port: number;
  rack?: string | null;
}

export interface KafkaCluster {
  bootstrap: string[];
  cluster_id?: string | null;
  controller_id?: number | null;
  brokers: KafkaBroker[];
  /** Count of user topics (internal `__*` topics excluded). */
  topics: number;
}

export interface KafkaTopic {
  name: string;
  partitions: number;
  replication_factor: number;
  /** Partitions whose in-sync replica set is smaller than the replica set. */
  under_replicated: number;
}

export interface KafkaTopicCreate {
  connection: string;
  environment?: string;
  name: string;
  partitions: number;
  replication_factor?: number;
  retention_ms?: number;
}

export interface KafkaTopicCreated {
  name: string;
  partitions: number;
  replication_factor: number;
  /** The broker config value, returned as a string. */
  retention_ms: string | number;
}

export interface KafkaGroupPartition {
  topic: string;
  partition: number;
  committed: number | null;
  end: number | null;
  lag: number | null;
}

export interface KafkaGroup {
  group_id: string;
  lag: number;
  partitions: KafkaGroupPartition[];
}

export interface KafkaGroups {
  groups: KafkaGroup[];
  /** More groups matched the prefix than one call returns (50). */
  truncated: boolean;
  /** Every consumer group on the cluster, before the prefix filter. */
  total: number;
}

/**
 * Kafka admin client (ADR-0015 decision 11). Cluster observation and topic
 * admin live on the **orchestrator**; the cluster is addressed by a Kafka
 * *connection* name (`?connection=`, optionally `&environment=` so the
 * environment's overrides apply). There is no Kafka registry of its own and
 * PayProbe never runs the cluster.
 */
@Injectable({ providedIn: "root" })
export class KafkaService {
  private readonly http = inject(HttpClient);
  private readonly cfg = inject(RuntimeConfigService);
  private get orch(): string {
    return `${this.cfg.runApiBase}/kafka`;
  }

  private target(connection: string, environment?: string): HttpParams {
    let p = new HttpParams().set("connection", connection);
    if (environment) p = p.set("environment", environment);
    return p;
  }

  cluster(connection: string, environment?: string): Observable<KafkaCluster> {
    return this.http.get<KafkaCluster>(`${this.orch}/cluster`, {
      params: this.target(connection, environment),
    });
  }

  topics(
    connection: string,
    environment?: string,
  ): Observable<{ topics: KafkaTopic[] }> {
    return this.http.get<{ topics: KafkaTopic[] }>(`${this.orch}/topics`, {
      params: this.target(connection, environment),
    });
  }

  createTopic(body: KafkaTopicCreate): Observable<KafkaTopicCreated> {
    return this.http.post<KafkaTopicCreated>(`${this.orch}/topics`, body);
  }

  deleteTopic(
    name: string,
    connection: string,
    environment?: string,
  ): Observable<{ deleted: string }> {
    return this.http.delete<{ deleted: string }>(
      `${this.orch}/topics/${encodeURIComponent(name)}`,
      { params: this.target(connection, environment) },
    );
  }

  groups(
    connection: string,
    prefix: string,
    environment?: string,
  ): Observable<KafkaGroups> {
    return this.http.get<KafkaGroups>(`${this.orch}/groups`, {
      params: this.target(connection, environment).set("prefix", prefix),
    });
  }
}
