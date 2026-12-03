/**
 * The connection types the "+ New connection" picker offers (ADR-0017
 * decision 3), grouped the way an operator thinks about them. `wizard` is the
 * guided route when one exists; every type also opens in the full editor.
 */
import { AdapterImpl } from "../connection.models";

export interface ConnectionTypeCard {
  key: string;
  family: "hosts" | "apis" | "messaging";
  label: string;
  /** One line under the label: what it typically reaches. */
  sub: string;
  icon: string;
  /** The adapter the full editor starts with. */
  adapter: AdapterImpl;
  /** What the guided setup walks through (or the editor's sections). */
  bullets: string[];
  /** `/connections/new/<type>`; absent = full editor only. */
  wizard?: string;
}

export const CONNECTION_FAMILIES: {
  key: ConnectionTypeCard["family"];
  label: string;
}[] = [
  { key: "hosts", label: "Card networks and hosts" },
  { key: "apis", label: "APIs" },
  { key: "messaging", label: "Messaging" },
];

export const CONNECTION_TYPES: ConnectionTypeCard[] = [
  {
    key: "iso8583",
    family: "hosts",
    label: "ISO 8583 over TCP",
    sub: "switch, acquirer host, issuer host",
    icon: "network",
    adapter: "tcp",
    bullets: [
      "who connects: PayProbe or the host",
      "dialect and framing, drawn as bytes",
      "the test shows every byte on the wire",
    ],
    wizard: "/connections/new/iso8583",
  },
  {
    key: "payshield",
    family: "hosts",
    label: "payShield HSM",
    sub: "host commands (NC, A0, KQ, ...)",
    icon: "key",
    adapter: "payshield",
    bullets: [
      "host, port and message header",
      "the test sends NC: LMK check value and firmware",
    ],
    wizard: "/connections/new/payshield",
  },
  {
    key: "db",
    family: "hosts",
    label: "Database probe",
    sub: "PostgreSQL / SQLite, read-only",
    icon: "database",
    adapter: "db_probe_core",
    bullets: [
      "engine, address, read-only user",
      "named queries, writes opt-in with cleanup",
    ],
  },
  {
    key: "http",
    family: "apis",
    label: "REST / HTTP",
    sub: "your API, or a provider pack",
    icon: "globe",
    adapter: "http",
    bullets: ["base URL and auth type", "the test GETs the base URL"],
  },
  {
    key: "grpc",
    family: "apis",
    label: "gRPC",
    sub: "target and schema",
    icon: "box",
    adapter: "grpc",
    bullets: [
      "target and TLS",
      "schema: descriptor set, .proto or reflection",
      "friendly action names for methods",
    ],
  },
  {
    key: "nats",
    family: "messaging",
    label: "NATS",
    sub: "subjects, queue groups, JetStream",
    icon: "message",
    adapter: "nats",
    bullets: [
      "PayProbe sends or answers",
      "servers and auth, tested live",
      "subjects and queue group, checked against what runs",
    ],
    wizard: "/connections/new/nats",
  },
  {
    key: "kafka",
    family: "messaging",
    label: "Kafka",
    sub: "a cluster you already run",
    icon: "message",
    adapter: "kafka",
    bullets: [
      "brokers and security, tested live",
      "topics picked from the cluster",
    ],
    wizard: "/connections/new/kafka",
  },
];
