/**
 * Kafka connection wizard (ADR-0015 #20): the pure part. Form state, the
 * checks that gate each step, and the mapping onto the ordinary
 * {@link Connection} model, so the wizard saves exactly what the full editor
 * would (one emitter: `toAdapterConfig`). Nothing here talks to a server.
 */
import {
  Connection,
  DEFAULT_KAFKA,
  KafkaCodec,
  KafkaSaslMechanism,
  KafkaSecurityProtocol,
  blankConnection,
  kafkaAvroProblems,
  kafkaUsesSasl,
  kafkaUsesTls,
  splitList,
} from "./connection.models";

/** outbound: scenario steps produce / request / consume against your service.
 *  inbound: a simulator or participant flow consumes requests and replies. */
export type KafkaDirection = "outbound" | "inbound";

export interface KafkaWizardForm {
  direction: KafkaDirection | null;
  name: string;
  description: string;
  /** `host:port` entries, comma or newline separated. */
  bootstrap: string;
  securityProtocol: KafkaSecurityProtocol;
  saslMechanism: KafkaSaslMechanism;
  username: string;
  password: string;
  caPem: string;
  /** outbound: the topic requests are produced to. */
  topic: string;
  /** outbound: where `request` waits for replies; inbound: fallback reply topic. */
  replyTopic: string;
  /** inbound: the topics a responder consumes. */
  topics: string;
  /** inbound: consumer group; empty = PayProbe's default per flow / simulator. */
  groupId: string;
  codec: KafkaCodec;
  /** codec avro (ADR-0016): the team's Schema Registry, read only. Token,
   *  CA and subject pins are set in the full editor. */
  registryUrl: string;
  registryUsername: string;
  registryPassword: string;
  createMissing: boolean;
  partitions: number;
  correlationHeader: string;
  replyTopicHeader: string;
  requestTimeoutSec: number;
}

export function blankKafkaWizard(): KafkaWizardForm {
  return {
    direction: null,
    name: "",
    description: "",
    bootstrap: "",
    securityProtocol: "PLAINTEXT",
    saslMechanism: "PLAIN",
    username: "",
    password: "",
    caPem: "",
    topic: "",
    replyTopic: "",
    topics: "",
    groupId: "",
    codec: "json",
    registryUrl: "",
    registryUsername: "",
    registryPassword: "",
    createMissing: false,
    partitions: DEFAULT_KAFKA.createPartitions ?? 3,
    correlationHeader: DEFAULT_KAFKA.correlationHeader,
    replyTopicHeader: DEFAULT_KAFKA.replyTopicHeader,
    requestTimeoutSec: DEFAULT_KAFKA.requestTimeoutSec,
  };
}

/** The name the registry stores (mirror of scenario-service `slug()`). */
export function slugName(text: string): string {
  const s = text
    .toLowerCase()
    .replace(/[^a-z0-9_]+/g, "_")
    .replace(/^_+|_+$/g, "");
  return s || "connection";
}

/** Bootstrap entries that are not `host:port` with a numeric port. */
export function badBootstrap(text: string): string[] {
  return splitList(text).filter((s) => !/^[^\s:]+:\d{1,5}$/.test(s));
}

/** Kafka topic names: 1 to 249 of letters, digits, `.`, `_`, `-`. */
export function badTopicName(name: string): boolean {
  return !/^[A-Za-z0-9._-]{1,249}$/.test(name);
}

/** Every topic the connection will name, in the order the backend checks. */
export function wizardTopics(f: KafkaWizardForm): string[] {
  const names =
    f.direction === "inbound"
      ? [...splitList(f.topics), f.replyTopic.trim()]
      : [f.topic.trim(), f.replyTopic.trim()];
  return [...new Set(names.filter(Boolean))];
}

/** Why step 1 (direction + name) cannot continue; empty = it can. */
export function directionProblems(
  f: KafkaWizardForm,
  existingNames: readonly string[],
): string[] {
  const out: string[] = [];
  if (!f.direction) out.push("Choose what PayProbe does on this cluster.");
  if (!f.name.trim()) out.push("Give the connection a name.");
  else if (existingNames.includes(slugName(f.name)))
    out.push(`A connection named "${slugName(f.name)}" already exists.`);
  return out;
}

/** Why the cluster step cannot be tested yet; empty = it can. */
export function clusterProblems(f: KafkaWizardForm): string[] {
  const out: string[] = [];
  if (!splitList(f.bootstrap).length) out.push("Enter at least one broker.");
  const bad = badBootstrap(f.bootstrap);
  if (bad.length) out.push(`Not host:port: ${bad.join(", ")}`);
  if (kafkaUsesSasl(f.securityProtocol)) {
    if (!f.username.trim()) out.push("SASL needs a username.");
    if (!f.password) out.push("SASL needs a password.");
  }
  return out;
}

/** Why the topics step cannot be checked yet; empty = it can. */
export function topicProblems(f: KafkaWizardForm): string[] {
  const out: string[] = [];
  if (f.direction === "inbound" && !splitList(f.topics).length)
    out.push("Enter the topic(s) the responder consumes.");
  if (f.direction === "outbound" && !f.topic.trim())
    out.push("Enter the topic requests are produced to.");
  const bad = wizardTopics(f).filter(badTopicName);
  if (bad.length)
    out.push(
      `Not a valid Kafka topic name: ${bad.join(", ")} (letters, digits, . _ -)`,
    );
  if (f.createMissing && !(f.partitions >= 1 && f.partitions <= 1000))
    out.push("Partitions must be between 1 and 1000.");
  out.push(...kafkaAvroProblems(toConnection(f).kafka));
  return out;
}

/** The ordinary connection the wizard saves; same shape the editor emits. */
export function toConnection(f: KafkaWizardForm): Connection {
  const c = blankConnection(slugName(f.name));
  c.adapter = "kafka";
  c.mode = f.direction === "inbound" ? "inbound" : "outbound";
  c.port = 9092; // unused: the bootstrap list wins
  if (f.description.trim()) c.description = f.description.trim();
  const sasl = kafkaUsesSasl(f.securityProtocol);
  c.kafka = {
    ...DEFAULT_KAFKA,
    bootstrapServers: splitList(f.bootstrap).join(", "),
    topic: f.direction === "outbound" ? f.topic.trim() : "",
    topics: f.direction === "inbound" ? splitList(f.topics).join(", ") : "",
    replyTopic: f.replyTopic.trim(),
    groupId: f.direction === "inbound" ? f.groupId.trim() : "",
    codec: f.codec,
    requestTimeoutSec: f.requestTimeoutSec,
    correlationHeader: f.correlationHeader.trim(),
    replyTopicHeader: f.replyTopicHeader.trim(),
    createTopics: f.createMissing,
    createPartitions: f.createMissing ? f.partitions : null,
    securityProtocol: f.securityProtocol,
    saslMechanism: sasl ? f.saslMechanism : "PLAIN",
    authUsername: sasl ? f.username.trim() : "",
    authPassword: sasl ? f.password : "",
    tlsCaPem: kafkaUsesTls(f.securityProtocol) ? f.caPem.trim() : "",
    ...(f.codec === "avro"
      ? {
          registryUrl: f.registryUrl.trim(),
          registryUsername: f.registryUsername.trim(),
          registryPassword: f.registryPassword,
        }
      : {}),
  };
  return c;
}
