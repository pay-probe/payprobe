import {
  Connection,
  DEFAULT_KAFKA,
  blankConnection,
  extraKeyNames,
  fromAdapterConfig,
  healthCheckToApi,
  kafkaAvroProblems,
  toAdapterConfig,
} from "./connection.models";

/** The form's round-trip of a stored connection must never drop a key it has
 *  no field for: a portal save on 2026-11-09 lost `health_check` and
 *  `message_format_id`, which turned a healthy host into "unhealthy" and
 *  decoded approvals as DE 39 "94". */
describe("connection.models round-trip", () => {
  const posHost = {
    name: "pos_host",
    adapter: "tcp",
    protocol: "iso8583",
    host: "10.0.1.50",
    port: 7001,
    mode: "outbound",
    disabled: false,
    default: false,
    listen_port: null,
    description: "POS host (test)",
    environment_overrides: {},
    external: false,
    response_timeout_sec: 15,
    health_check: { mode: "connect" },
    message_format_id: "pos-dialect",
    framing: {
      length_prefix_bytes: 4,
      length_encoding: "ascii",
      header: "ISO",
    },
    sign_on: {
      enabled: true,
      payload: { mti: "0800", values: { "70": "001" } },
    },
    mac: { key_ref: "zak-1", fields: "64" },
    mhdr: "6000000000",
  };

  it("keeps health_check and message_format_id through load → save", () => {
    const form = fromAdapterConfig("pos_host", posHost);
    expect(form.healthCheck.mode).toBe("connect");
    expect(form.messageFormatId).toBe("pos-dialect");
    expect(form.description).toBe("POS host (test)");
    const out = toAdapterConfig(form);
    expect(out["health_check"]).toEqual({ mode: "connect" });
    expect(out["message_format_id"]).toBe("pos-dialect");
    expect(out["response_timeout_sec"]).toBe(15);
  });

  it("drops the removed match_mti / response_mti_map on save", () => {
    const stored = {
      ...posHost,
      correlation: {
        field: "37",
        match_mti: true,
        response_mti_map: { "0200": "0210" },
      },
    };
    const out = toAdapterConfig(fromAdapterConfig("pos_host", stored));
    expect(out["correlation"]).toEqual({ field: "37" });
  });

  it("re-emits top-level keys the form has no field for", () => {
    const out = toAdapterConfig(fromAdapterConfig("pos_host", posHost));
    expect(out["mac"]).toEqual({ key_ref: "zak-1", fields: "64" });
    expect(out["mhdr"]).toBe("6000000000");
  });

  it("re-emits unmodelled sub-keys of modelled sections under the form's keys", () => {
    const form = fromAdapterConfig("pos_host", posHost);
    const out = toAdapterConfig(form) as Record<string, any>;
    expect(out["framing"]).toEqual({
      length_prefix_bytes: 4,
      length_encoding: "ascii",
      header: "ISO",
    });
    expect(out["sign_on"]).toEqual({
      enabled: true,
      payload: { mti: "0800", values: { "70": "001" } },
    });
    expect(extraKeyNames(form.extra)).toEqual([
      "framing.header",
      "mac",
      "mhdr",
      "sign_on.payload",
    ]);
  });

  it("never carries backend metadata or nulls into extra", () => {
    const form = fromAdapterConfig("pos_host", posHost);
    for (const k of [
      "name",
      "listen_port",
      "mode",
      "disabled",
      "default",
      "environment_overrides",
      "description",
      "external",
      "service",
    ])
      expect(k in form.extra)
        .withContext(k)
        .toBeFalse();
  });

  it("reads the service a connection names and never sends it to a worker (ADR-0022)", () => {
    const form = fromAdapterConfig("pos_host", {
      ...posHost,
      service: "card-switch",
    });
    expect(form.service).toBe("card-switch");
    expect("service" in form.extra).toBeFalse();
    // the worker-shaped config: Export, Test and the environment map use it
    expect("service" in toAdapterConfig(form)).toBeFalse();
    expect(fromAdapterConfig("pos_host", posHost).service).toBeFalsy();
  });

  it("keeps external: true on a provider connection (ADR-0009 load refusal)", () => {
    const stripe = {
      adapter: "http",
      base_url: "https://api.stripe.com",
      external: true,
      auth: { kind: "bearer", secret_ref: "stripe" },
    };
    const out = toAdapterConfig(fromAdapterConfig("stripe", stripe));
    expect(out["external"]).toBeTrue();
    expect(out["auth"]).toEqual({ kind: "bearer", secret_ref: "stripe" });
    expect(out["base_url"]).toBe("https://api.stripe.com");
  });

  it("does not resurrect a modelled field the user reset to its default", () => {
    const form = fromAdapterConfig("pos_host", posHost);
    form.responseTimeoutSec = 30;
    form.healthCheck.mode = "probe";
    form.messageFormatId = "";
    form.signOn = false;
    const out = toAdapterConfig(form) as Record<string, any>;
    expect("response_timeout_sec" in out).toBeFalse();
    expect("health_check" in out).toBeFalse();
    expect("message_format_id" in out).toBeFalse();
    // the sign-on payload survives, but without `enabled` the worker skips it
    expect(out["sign_on"]).toEqual({
      payload: { mti: "0800", values: { "70": "001" } },
    });
  });

  it("emits the health-check section sparsely and parses its payload", () => {
    expect(healthCheckToApi(blankConnection().healthCheck)).toEqual({});
    expect(
      healthCheckToApi({
        mode: "message",
        action: "",
        payloadJson: '{"mti": "0800", "values": {"70": "001"}}',
        settleMs: null,
      }),
    ).toEqual({
      mode: "message",
      payload: { mti: "0800", values: { "70": "001" } },
    });
    expect(
      healthCheckToApi({
        mode: "connect",
        action: "",
        payloadJson: "",
        settleMs: 500,
      }),
    ).toEqual({ mode: "connect", settle_ms: 500 });
  });

  it("passes unknown keys through for every adapter kind", () => {
    const cases: Record<string, Record<string, unknown>>[] = [
      [
        {
          adapter: "grpc",
          target: "h:1",
          tls: { enabled: true, sni: "x" },
          deadline: 3,
        },
      ],
      [
        {
          adapter: "nats",
          servers: ["nats://b:4222"],
          auth: { token: "t", user: "u" },
          tls: {},
        },
      ],
      [
        {
          adapter: "kafka",
          bootstrap_servers: ["b1:9092", "b2:9092"],
          auth: { username: "u", password: "p", token_url: "x" },
          tls: { ca_pem: "PEM", verify_depth: 2 },
          create_topics: { partitions: 6, min_insync: 2 },
          linger_ms: 5,
        },
      ],
      [{ adapter: "payshield", host: "h", port: 1500, lmk_id: "01" }],
      [
        {
          adapter: "db_probe_core",
          host: "h",
          port: 5432,
          engine: "postgresql",
          ssl: "require",
        },
      ],
    ].map((c) => ({ cfg: c[0] }));
    for (const { cfg } of cases) {
      const out = toAdapterConfig(fromAdapterConfig("x", cfg)) as Record<
        string,
        any
      >;
      for (const k of Object.keys(cfg)) {
        if (k === "tls" && cfg["adapter"] === "nats") continue; // empty object: nothing to keep
        expect(out[k]).withContext(`${cfg["adapter"]}.${k}`).toEqual(cfg[k]);
      }
    }
  });

  // ADR-0015: the Kafka form mirrors the NATS branch.
  const kafkaFull = {
    adapter: "kafka",
    bootstrap_servers: ["broker-1:9092", "broker-2:9092"],
    topic: "pay.auth",
    topics: ["pay.auth", "pay.reversal"],
    reply_topic: "pay.auth.reply",
    group_id: "issuers",
    codec: "iso8583",
    acks: 1,
    request_timeout_sec: 5,
    headers: { source: "payprobe" },
    reply_headers: { correlation: "x-corr" },
    create_topics: {
      partitions: 6,
      replication_factor: 3,
      retention_ms: 600000,
      retention_bytes: 1048576,
    },
    delete_on_stop: true,
    security_protocol: "SASL_SSL",
    sasl_mechanism: "SCRAM-SHA-512",
    auth: { username: "payprobe", password: "••••cret" },
    tls: {
      ca_pem: "-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----",
    },
  };

  it("round-trips every modelled Kafka key", () => {
    const form = fromAdapterConfig("bus", kafkaFull);
    expect(form.adapter).toBe("kafka");
    expect(form.kafka.bootstrapServers).toBe("broker-1:9092, broker-2:9092");
    expect(form.kafka.acks).toBe("1");
    expect(form.extra).toEqual({});
    expect(toAdapterConfig(form)).toEqual(kafkaFull);
  });

  it("omits Kafka defaults and uses host/port without a bootstrap list", () => {
    const form = fromAdapterConfig("bus", {
      adapter: "kafka",
      host: "broker-1",
      port: 9092,
      acks: "all",
      codec: "json",
      request_timeout_sec: 2,
      delete_on_stop: false,
      security_protocol: "PLAINTEXT",
      sasl_mechanism: "PLAIN",
      reply_headers: {
        correlation: "kafka_correlationId",
        reply_topic: "kafka_replyTopic",
      },
    });
    expect(toAdapterConfig(form)).toEqual({
      adapter: "kafka",
      host: "broker-1",
      port: 9092,
    });
    form.kafka.bootstrapServers = "b1:9092,\nb2:9092";
    const out = toAdapterConfig(form);
    expect(out["bootstrap_servers"]).toEqual(["b1:9092", "b2:9092"]);
    expect("host" in out).toBeFalse();
  });

  it("sends a masked Kafka password back unchanged", () => {
    const form = fromAdapterConfig("bus", {
      adapter: "kafka",
      host: "broker-1",
      auth: { username: "u", password: "••••1234" },
    });
    expect(form.kafka.authPassword).toBe("••••1234");
    expect(toAdapterConfig(form)["auth"]).toEqual({
      username: "u",
      password: "••••1234",
    });
  });

  // ADR-0016: codec avro, its Schema Registry section and the subject pins.
  const kafkaAvro = {
    adapter: "kafka",
    host: "broker-1",
    port: 9092,
    topic: "pay.auth",
    codec: "avro",
    schema_registry: {
      url: "https://registry:8081",
      auth: { username: "svc", password: "••••cret" },
      tls: { ca_pem: "-----BEGIN CERTIFICATE-----" },
      timeout_sec: 3,
    },
    avro: {
      value_subjects: { "pay.auth": "auth-v2" },
      schema_ids: { "pay.auth.reply": 42 },
    },
  };

  it("round-trips the Avro codec, the registry section and the pins", () => {
    const form = fromAdapterConfig("bus", kafkaAvro);
    expect(form.kafka.codec).toBe("avro");
    expect(form.kafka.registryPassword).toBe("••••cret");
    expect(form.extra).toEqual({});
    expect(kafkaAvroProblems(form.kafka)).toEqual([]);
    expect(toAdapterConfig(form)).toEqual(kafkaAvro);
  });

  it("keeps a registry token and an unmodelled registry key", () => {
    const cfg = {
      adapter: "kafka",
      host: "broker-1",
      port: 9092,
      codec: "avro",
      schema_registry: {
        url: "https://registry:8081",
        auth: { token: "••••abcd" },
        proxy: "http://egress:3128",
      },
    };
    expect(toAdapterConfig(fromAdapterConfig("bus", cfg))).toEqual(cfg);
  });

  it("names what blocks saving an Avro connection", () => {
    const k = (over: Record<string, unknown>) =>
      ({ ...DEFAULT_KAFKA, codec: "avro", ...over }) as typeof DEFAULT_KAFKA;
    expect(kafkaAvroProblems(k({}))).toEqual([
      "Avro needs the Schema Registry URL.",
    ]);
    expect(kafkaAvroProblems(k({ registryUrl: "registry:8081" }))[0]).toContain(
      "http:// or https://",
    );
    expect(
      kafkaAvroProblems(k({ registryUrl: "https://u:p@registry" }))[0],
    ).toContain("not in the URL");
    expect(
      kafkaAvroProblems(k({ registryUrl: "https://r", avroPinsJson: "[1]" })),
    ).toEqual(["Subject / id pins must be a JSON object."]);
    expect(kafkaAvroProblems({ ...DEFAULT_KAFKA })).toEqual([]);
  });

  it("keeps Kafka security keys when the protocol is set back to PLAINTEXT", () => {
    const form = fromAdapterConfig("bus", kafkaFull);
    form.kafka.securityProtocol = "PLAINTEXT";
    const out = toAdapterConfig(form);
    expect("security_protocol" in out).toBeFalse();
    expect(out["auth"]).toEqual(kafkaFull.auth);
    expect(out["tls"]).toEqual(kafkaFull.tls);
  });

  it("treats an empty create_topics as never-create and always emits partitions when on", () => {
    const off = fromAdapterConfig("bus", {
      adapter: "kafka",
      host: "h",
      create_topics: {},
    });
    expect(off.kafka.createTopics).toBeFalse();
    expect("create_topics" in toAdapterConfig(off)).toBeFalse();
    const on = blankConnection("bus");
    on.adapter = "kafka";
    on.host = "h";
    on.kafka.createTopics = true;
    expect(toAdapterConfig(on)["create_topics"]).toEqual({ partitions: 3 });
  });

  it("switching create topics off drops the whole section, unknown sub-keys too", () => {
    const form = fromAdapterConfig("bus", {
      adapter: "kafka",
      host: "h",
      create_topics: { partitions: 6, min_insync: 2 },
    });
    expect(form.kafka.createTopics).toBeTrue();
    form.kafka.createTopics = false;
    expect("create_topics" in toAdapterConfig(form)).toBeFalse();
  });

  it("emits only the changed Kafka reply-header name", () => {
    const form = fromAdapterConfig("bus", { adapter: "kafka", host: "h" });
    form.kafka.replyTopicHeader = "x-reply";
    expect(toAdapterConfig(form)["reply_headers"]).toEqual({
      reply_topic: "x-reply",
    });
  });

  it("never throws on half-typed Kafka headers JSON (it is just not emitted)", () => {
    const form = fromAdapterConfig("bus", { adapter: "kafka", host: "h" });
    form.kafka.headersJson = '{"source": ';
    expect("headers" in toAdapterConfig(form)).toBeFalse();
  });

  it("a blank connection has an empty passthrough", () => {
    const b: Connection = blankConnection("n");
    expect(b.extra).toEqual({});
    expect("mac" in toAdapterConfig(b)).toBeFalse();
  });
});
