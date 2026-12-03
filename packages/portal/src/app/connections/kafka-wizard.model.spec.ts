import { toAdapterConfig } from "./connection.models";
import {
  KafkaWizardForm,
  badBootstrap,
  blankKafkaWizard,
  clusterProblems,
  directionProblems,
  slugName,
  toConnection,
  topicProblems,
  wizardTopics,
} from "./kafka-wizard.model";

/** The Kafka wizard (ADR-0015 #20) must save exactly what the full editor
 *  would, gate each step on what the backend needs, and name the connection
 *  the way the registry stores it. */
describe("kafka wizard model", () => {
  const form = (over: Partial<KafkaWizardForm>): KafkaWizardForm => ({
    ...blankKafkaWizard(),
    ...over,
  });

  it("slugs names like scenario-service", () => {
    expect(slugName("Kafka-Auth prod")).toBe("kafka_auth_prod");
    expect(slugName("  __x__ ")).toBe("x");
    expect(slugName("!!!")).toBe("connection");
  });

  it("step 1 needs a direction and a free name", () => {
    expect(directionProblems(blankKafkaWizard(), []).length).toBe(2);
    const f = form({ direction: "outbound", name: "Kafka-Auth" });
    expect(directionProblems(f, [])).toEqual([]);
    expect(directionProblems(f, ["kafka_auth"])).toEqual([
      'A connection named "kafka_auth" already exists.',
    ]);
  });

  it("step 2 checks host:port entries and SASL credentials", () => {
    expect(badBootstrap("b1:9092, b2, b3:x")).toEqual(["b2", "b3:x"]);
    expect(clusterProblems(form({ bootstrap: "b1:9092" }))).toEqual([]);
    const sasl = form({ bootstrap: "b1:9092", securityProtocol: "SASL_SSL" });
    expect(clusterProblems(sasl)).toEqual([
      "SASL needs a username.",
      "SASL needs a password.",
    ]);
  });

  it("step 3 needs the topic for the chosen direction, with valid names", () => {
    expect(topicProblems(form({ direction: "outbound" }))).toEqual([
      "Enter the topic requests are produced to.",
    ]);
    expect(topicProblems(form({ direction: "inbound" }))).toEqual([
      "Enter the topic(s) the responder consumes.",
    ]);
    const bad = form({ direction: "outbound", topic: "pay auth" });
    expect(topicProblems(bad)[0]).toContain("pay auth");
  });

  it("lists the topics the backend will check, without duplicates", () => {
    const out = form({
      direction: "outbound",
      topic: "pay.auth",
      replyTopic: "pay.auth.reply",
      topics: "ignored",
    });
    expect(wizardTopics(out)).toEqual(["pay.auth", "pay.auth.reply"]);
    const inn = form({
      direction: "inbound",
      topics: "pay.auth, pay.refund",
      replyTopic: "pay.auth",
      topic: "ignored",
    });
    expect(wizardTopics(inn)).toEqual(["pay.auth", "pay.refund"]);
  });

  it("an outbound SASL_SSL form saves the editor's worker-shaped config", () => {
    const f = form({
      direction: "outbound",
      name: "Kafka Auth",
      bootstrap: "b1:9092\nb2:9092",
      securityProtocol: "SASL_SSL",
      saslMechanism: "SCRAM-SHA-512",
      username: "svc",
      password: "pw",
      topic: "pay.auth",
      replyTopic: "pay.auth.reply",
      groupId: "dropped-for-outbound",
    });
    const c = toConnection(f);
    expect(c.name).toBe("kafka_auth");
    expect(c.mode).toBe("outbound");
    expect(toAdapterConfig(c)).toEqual({
      adapter: "kafka",
      bootstrap_servers: ["b1:9092", "b2:9092"],
      topic: "pay.auth",
      reply_topic: "pay.auth.reply",
      security_protocol: "SASL_SSL",
      sasl_mechanism: "SCRAM-SHA-512",
      auth: { username: "svc", password: "pw" },
    });
  });

  it("an inbound form with create-missing saves topics, group and create_topics", () => {
    const f = form({
      direction: "inbound",
      name: "iss",
      bootstrap: "b1:9092",
      topics: "pay.auth",
      groupId: "issuer-sim",
      createMissing: true,
      partitions: 6,
      username: "left-over",
      password: "left-over",
    });
    const cfg = toAdapterConfig(toConnection(f));
    expect(cfg).toEqual({
      adapter: "kafka",
      bootstrap_servers: ["b1:9092"],
      topics: ["pay.auth"],
      group_id: "issuer-sim",
      create_topics: { partitions: 6 },
    });
  });

  it("an Avro form needs a registry URL and saves the registry section", () => {
    const base = form({
      direction: "outbound",
      name: "auth",
      bootstrap: "b1:9092",
      topic: "pay.auth",
      codec: "avro",
    });
    expect(topicProblems(base)).toEqual([
      "Avro needs the Schema Registry URL.",
    ]);
    const f = {
      ...base,
      registryUrl: "https://registry:8081",
      registryUsername: "svc",
      registryPassword: "pw",
    };
    expect(topicProblems(f)).toEqual([]);
    expect(toAdapterConfig(toConnection(f))).toEqual({
      adapter: "kafka",
      bootstrap_servers: ["b1:9092"],
      topic: "pay.auth",
      codec: "avro",
      schema_registry: {
        url: "https://registry:8081",
        auth: { username: "svc", password: "pw" },
      },
    });
    // switching back to JSON drops the registry fields from what is saved
    const json = toAdapterConfig(toConnection({ ...f, codec: "json" }));
    expect("schema_registry" in json).toBeFalse();
  });
});
