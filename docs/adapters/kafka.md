# Testing a Kafka-based system

PayProbe connects to a Kafka cluster your team already runs. It produces,
sends request/reply messages, waits for events, and stands in for a consumer
(a simulator or a participant flow). It never runs, embeds or reconfigures
the cluster. Decision records: ADR-0015 (the adapter family) and ADR-0016
(Avro with your Schema Registry).

The client library is `aiokafka` (`>=0.15,<1`). It is optional. A worker or
orchestrator without it reports the `kafka` adapter as unavailable; the
images install it. The `avro` codec also needs `fastavro` (`>=1.9,<2`) and
`httpx`; all three come with the worker's `kafka` extra
(`pip install -e "packages/worker[kafka]"`).

## 1. Create the connection

The quickest way is the **Kafka wizard** (Connections page, *+ New
connection*, Kafka, *Guided setup*; or `/connections/new/kafka`; the old
`/connections/kafka-wizard` redirects there). It shares its frame with the
other connection wizards ([connection-wizards.md](connection-wizards.md)):

1. **What PayProbe does**: *sends* (scenario steps and load runs produce,
   request, consume) or *answers* (a responder simulator or a participant flow
   consumes requests), plus the name. Names are stored slugged
   (`Kafka-Auth` becomes `kafka_auth`).
2. **Cluster + security**: bootstrap brokers, security protocol, SASL
   mechanism and credentials, an optional private CA. *Test cluster* must pass
   before you continue; changing any of these clears the result.
3. **Topics**: pick from the topics the cluster listed or type one (an ACL
   can hide a topic from the list). Missing topics are marked; either create
   them on your cluster, or tick *create at the first connect of a run*.
   *Check topics* must pass.
4. **Review + save**: request/reply header names and timeout (defaults are
   the Spring Kafka convention). Nothing is saved before this step. After
   saving you land in the full editor for the new connection.

The full editor (Connections page, adapter **Kafka**) edits every key. The
worker-shaped config:

```json
{
  "adapter": "kafka",
  "host": "broker-1", "port": 9092,
  "topic": "pay.auth",
  "reply_topic": "pay.auth.reply",
  "codec": "json",
  "security_protocol": "SASL_SSL",
  "sasl_mechanism": "SCRAM-SHA-512",
  "auth": {"username": "payprobe", "password": "..."}
}
```

| Key | Meaning | Default |
|---|---|---|
| `host`, `port` | one bootstrap broker | `127.0.0.1`, `9092` |
| `bootstrap_servers` | list of `host:port`; wins over host/port | none |
| `topic` | default topic for produce, request and consume | none |
| `topics` | topics a responder consumes | `[topic]` |
| `reply_topic` | where `request` waits for replies | none |
| `group_id` | consumer group of a responder | `payprobe.flow.<flow_id>` / `payprobe.sim.<simulator_id>` |
| `codec` | `json`, `bytes`, `iso8583` or `avro` (section 2); any other name is refused at connect | `json` |
| `schema_registry` | `avro` only: `{url, auth: {username, password} or {token}, tls: {ca_pem}, timeout_sec}` | none |
| `avro` | `avro` only, optional pins: `{value_subjects: {topic: subject}, schema_ids: {topic: id}}` | subject `<topic>-value`, latest version |
| `acks` | `all`, `1` or `0` | `all` |
| `request_timeout_sec` | wait for a reply or an event | `2.0` |
| `headers` | static headers on every produced message | `{}` |
| `reply_headers` | names of the correlation and reply-topic headers | `kafka_correlationId`, `kafka_replyTopic` |
| `create_topics` | `{partitions, replication_factor, retention_ms, retention_bytes}`: create `topic` and `reply_topic` when missing | absent: never create |
| `delete_on_stop` | delete topics this connection created | `false` |
| `security_protocol` | `PLAINTEXT`, `SSL`, `SASL_PLAINTEXT`, `SASL_SSL` | `PLAINTEXT` |
| `sasl_mechanism` | `PLAIN`, `SCRAM-SHA-256`, `SCRAM-SHA-512` | `PLAIN` |
| `auth.password` | SASL password; encrypted at rest, listed masked in the Secrets Vault | none |
| `tls.ca_pem` | extra CA certificate (PEM) trusted on top of the system store | none |

TLS always verifies the broker certificate. There is no setting that turns
verification off.

The SASL password: put the value itself in `auth.password`. With
`PAYPROBE_SECRET_KEY` set it is encrypted at rest and listed masked in the
Secrets Vault. The connections API returns it masked (`••••` and a
fingerprint), like every secret-named connection field; the orchestrator
reads the value from the registry's `/material/` routes, which a user token
cannot call. Saving the form with the mask in it keeps the stored password.
Do not use a `${key.NAME}` reference here: a reference inside a connection is
not resolved for scenario runs or participant flows.

The orchestrator must reach every broker the cluster **advertises**, not only
the bootstrap address. A cluster that advertises `localhost` works only from
the broker's own host.

Check it: **Test** on the connection, or **Diagnostics**, layer `kafka`. Both
are read-only (cluster metadata and topic existence; a Test never creates a
topic, even with `create_topics` set) and share one rule:

| Result | Meaning |
|---|---|
| reachable, N broker(s), partitions per topic | ready |
| `brokers reachable (3); topic 'pay.auth.reply' does not exist` | create the topic, fix the name, or set `create_topics` |
| a missing topic with `create_topics` set | Test passes with a note; Diagnostics shows `warn`: created at the first connect of a run |
| `no answer from the brokers within 12 s` | wrong address, a firewall, or a listener for another security protocol |
| `connection has no brokers configured` | neither `host` nor `bootstrap_servers` is set |
| `schema registry reachable; topic 'pay.auth.reply' (pay.auth.reply-value): ... not found` | codec `avro`: register the value schema in your registry, or pin a subject or id (section 2) |
| `schema registry unreachable at https://...: ConnectError` | codec `avro`: wrong URL, a firewall, or a certificate the CA does not cover |

The topics checked are `topic`, every entry of `topics` and `reply_topic`.
With codec `avro` each of them must also resolve to a value schema: a topic
PayProbe only reads still has to, because one rule serves Test and
Diagnostics. Pin a subject for such a topic when its name is not
`<topic>-value`.

## 2. Avro with your Schema Registry

Codec `avro` reads and writes the framing every common Kafka Avro client
uses: byte 0 is `0x00`, bytes 1 to 4 are the schema id (big-endian), then the
Avro binary body. Schemas come from your team's Schema Registry, which
PayProbe only reads: `GET /subjects/{subject}/versions/latest` and
`GET /schemas/ids/{id}`. It never registers, changes or deletes a schema, and
PayProbe runs no registry of its own.

```json
{
  "name": "kafka_auth_avro",
  "adapter": "kafka",
  "bootstrap_servers": ["broker-1:9092"],
  "topic": "pay.auth",
  "reply_topic": "pay.auth.reply",
  "codec": "avro",
  "schema_registry": {
    "url": "https://schema-registry:8081",
    "auth": {"username": "svc-payprobe", "password": "..."}
  }
}
```

Which schema:

- **Producing** to a topic uses the latest version of the subject
  `<topic>-value`. `avro.value_subjects` pins another subject for a topic,
  `avro.schema_ids` pins a fixed schema id. A responder encodes its reply with
  the reply topic's subject.
- **Consuming** decodes by the id in the message header, whatever subject
  registered it.
- The connection's `topic` (a responder: its `reply_topic`) is resolved when
  it connects. A missing subject fails the connect or the simulator start
  with the registry's message; nothing is sent.

Values stay JSON in scenarios, rules, assertions and traces:

| Avro type | Decoded to | Accepted when producing |
|---|---|---|
| `decimal` (bytes or fixed) | string with the schema's scale, `"1500.50"` | string or number; more decimal places than the scale is refused, never rounded |
| `timestamp-millis`, `timestamp-micros` | ISO 8601 UTC, `"2026-12-03T10:15:30.123000Z"` | ISO string, or epoch number in the type's unit |
| `date` | `"2026-12-03"` | that string, or days since 1970-01-01 |
| `time-millis`, `time-micros` | `"10:15:30.250000"` | that string, or the type's integer |
| `uuid` | string | string |
| `bytes`, `fixed` | lowercase hex | hex string |
| `int`, `long`, `float`, `double` | number | number, or a numeric string |
| `boolean` | `true` / `false` | boolean, or `"true"` / `"false"` |
| `enum` | symbol | symbol |
| union with `null` | value or `null` | value or `null` |

A missing field takes the schema's default; a missing field with no default
fails the step with the field's path. A field the schema does not have is
dropped, as the reference serializer does, so a misspelt field that has a
default is not an error: check the decoded body when a value looks unset. Ordering comparisons treat a decimal
string as a number: `gte` and `lte` in rules and `consume` matches, `lt`,
`lte`, `gt` and `gte` in flow conditions and step assertions. So
`{"amount": {"gte": 1000}}` matches `"1500.50"`. `eq` in rules, matches and
step assertions compares the value as given: write `"1500.50"`, not
`1500.5` (a flow condition's `eq` compares numbers).

A message that cannot be decoded does not stop a consumer. Its body becomes
`{"error": ..., "hex": ..., "len": ..., "schema_id": ...}`. The causes: no
`0x00` header (the producer did not use the registry framing), an id the
registry does not know, a schema type other than `AVRO` (Protobuf, JSON
Schema), a schema with references, the registry unreachable, or a body that
does not match its schema. Responses, consume results and the Network Trace
carry `schema_id` (`reply_schema_id` on a request).

A participant flow correlates hops in the Network Trace by a body field,
`correlation.field` on its connection (default `correlation_id`), which it
adds to every downstream message. An Avro schema without that field drops it;
set `correlation.field` to a field the schema has, for example `rrn`.

The registry `password` and `token` are secrets like `auth.password`:
encrypted at rest, listed masked in the Secrets Vault and returned masked by
the connections API; only the orchestrator reads the values. A URL
with credentials in it (`https://user:pass@host`) is refused. TLS always
verifies the registry certificate; `schema_registry.tls.ca_pem` adds a
private CA. Registry errors carry the HTTP status and the registry's message
(at most 200 characters), never a credential.

Cost: no registry call per message. One call per subject when a connection
first uses it (the id it returns is cached too) and one per unknown schema id;
concurrent lookups of one key share one call; at most 256 parsed schemas are
cached per connection instance; a failed lookup is answered from memory for
30 s, so a registry outage is not one call per message. Encode and decode cost
3.7 and 3.6 microseconds for a 5-field record (fastavro 1.14.0, measured
2026-12-03 on an Apple-silicon Mac).

Not supported (ADR-0016, out of scope): registering or evolving schemas,
Avro keys (keys stay text), inline schemas without a registry, Protobuf and
JSON Schema, schema references, other framings (8-byte ids, ids in headers),
Avro on NATS.

## 3. Scenario steps

The constructor's **Kafka (messaging)** target has three actions. Pick the
connection in the step's **Connection** field (under *Action*). A step with
no connection runs on the Kafka connection marked default; with no default
either it dials the adapter's built-in `127.0.0.1:9092` and fails with
`Unable to bootstrap from [('127.0.0.1', 9092, ...)]`. The editor warns
under the field when that would happen.

JSON parameters (*Message body*, *Headers*, *Match*) open in a JSON editor:
drag the grip to resize, *Expand* for full screen, type `$` for references
to earlier steps. A body that is valid JSON is stored as an object, also
when its string values hold `${...}`, so a later step can address a field of
what was sent: `${load_acct.request.payload.body.ASMS.msgId}`. Text that is
not valid JSON (an unquoted `${vars.amount}`) is sent as written.

| Action | What it does | Response fields |
|---|---|---|
| `produce` | sends one message and waits for the broker ack | `topic`, `partition`, `offset`, `timestamp` |
| `request` | sends with a correlation id and the reply topic in headers, waits for the reply carrying the same id | above plus `correlation_id`, `reply_topic`, `reply_key`, `reply_headers`, `data` |
| `consume` | waits for the first message on a topic that matches `match` | `topic`, `partition`, `offset`, `key`, `headers`, `body`, `scanned` |

Payload keys `topic`, `key`, `headers`, `partition`, `timeout`, `match` and
`since_ms` steer the send; they never reach the message body.

`request` follows the Spring Kafka `ReplyingKafkaTemplate` convention. The
service under test must copy the `kafka_correlationId` header back verbatim
and produce the reply to the topic named in `kafka_replyTopic`. Rename the
headers with `reply_headers` when the service uses other names.

`consume` proves "the switch emitted an event". Example: after an
authorization step, wait for the completion event with the same RRN:

```json
{"topic": "pay.auth.completed",
 "match": {"body.rrn": "${vars.rrn}", "headers.source": "switch"},
 "timeout": 5}
```

`match` uses the responder rule vocabulary: `eq` (or a bare value), `prefix`,
`contains`, `in`, `regex`, `gte`, `lte`, on dotted paths into `key`,
`headers` and `body`. Reading starts at `max(connect time, now - 30 s) - 2 s`,
found per partition by timestamp, so an event the previous step caused is not
missed. Pass `since_ms` (epoch ms) to start elsewhere.

## 4. Simulators and participant flows

A **Kafka responder** simulator (Simulators page preset) joins consumer group
`group_id`, decodes each message and matches rules on `topic`, `key`,
`headers.<name>` and `body.<path>`. It answers on the request's reply-topic
header, else the rule's `topic`, else the connection's `reply_topic`. It
copies the correlation header and reuses the request key. A message with no
reply topic is counted and not answered. Chaos (latency, drop, malformed,
partial) works as on every other responder.

To watch a topic without writing to it, start a responder with no
`reply_topic`, no rules and `"default": {"drop": true}`, and leave `group_id`
unset so it does not take partitions from the real consumer:

```json
{"protocol": "kafka", "bootstrap_servers": ["broker-1:9092"],
 "topics": ["pay.auth", "pay.auth.reply"], "codec": "json",
 "rules": [], "default": {"drop": true}}
```

The simulator's **Topics** breakdown counts records per topic, and every
record of a listen-only responder counts as `(drop)` under Response codes.
**Recent traffic** shows the last 8 records (the metrics page
and `GET /simulators/{id}` field `log`: the last 50) as
`topic[partition]@offset`, key and body; click a record for its headers and
the full body. The responder keeps every record it received in memory until
**Clear** (`POST /simulators/{id}/clear`) or stop, with no cap: stop it when
done on a busy topic.

A participant flow whose trigger connection is Kafka runs as a Kafka
consumer. The Network Trace records topic, partition, offset and group for
each hop.

Offsets: on its first partition assignment after start, a responder moves to
the end of every partition. Messages produced while no responder ran are
skipped on purpose; their requesters timed out long ago. Later rebalances
resume the group's committed offsets.

## 5. Networks: the topic claim

Kafka participants bind no port. A network claims `(cluster, topic, group)`
instead, checked before anything starts:

| Case | Result |
|---|---|
| instances of one flow | legal: one group, partitions split between them |
| two flows, same topic, same explicit `group_id` | legal: load-balanced |
| two flows, same topic, different explicit `group_id` | legal: deliberate fan-out |
| two flows, same topic, either without an explicit `group_id` | **409**: each would answer every request |

A group balances only up to the topic's partition count. A fourth instance on
a 3-partition topic is joined but idle: Live Sessions shows it with zero
partition rows. The planner does not check this; it makes no broker call.

## 6. The Kafka page

The Kafka page addresses a cluster through a Kafka connection. It shows
brokers, topics (partitions, replication factor, under-replicated
partitions), and consumer groups with lag per partition (end offset minus
committed offset, at most 50 groups per call, filtered by prefix). Creating
and deleting a topic there acts on your real cluster.

API: `GET /kafka/cluster`, `GET|POST /kafka/topics`,
`DELETE /kafka/topics/{name}`, `GET /kafka/groups`, all with
`?connection=<name>[&environment=<env>]`. MCP: `kafka_cluster`,
`list_kafka_topics`, `create_kafka_topic`, `delete_kafka_topic`,
`list_kafka_groups`.

## 7. What PayProbe leaves on your cluster

| Thing | Left behind? |
|---|---|
| topics PayProbe found | never modified or deleted |
| topics a connection created (`create_topics`) | kept, unless `delete_on_stop: true` |
| created topics' retention | `retention.ms = 3600000` (1 h) unless the spec sets it |
| consumer groups of responders and flows (`payprobe.flow.*`, `payprobe.sim.*`) | stay until the broker expires their offsets (`offsets.retention.minutes`, broker default 7 days); aiokafka has no group delete |
| `request` reply consumers | nothing: no group, no committed offsets |
| Schema Registry (codec `avro`) | nothing: PayProbe only reads it |

## 8. Cost and limits

- Every `request` client instance reads **every** reply on the reply topic and
  keeps its own. N load workers at R replies/s read N x R messages/s in total.
  This is what keeps a reply from landing at a sibling worker.
- `consume` opens one consumer per call. It is for functional assertions, not
  for load runs.
- Not supported: Protobuf and JSON Schema codecs (Avro is section 2);
  transactions and exactly-once; OAUTHBEARER and GSSAPI SASL.
- Throughput of the aiokafka produce path is not measured yet. Measure your
  load run before quoting a TPS.

## 9. Testing the adapter against a real broker

The fake-cluster suites run anywhere (`aiokafka` installed). The real-broker
round trip is opt-in:

```bash
docker run -d --rm --name pp-kafka-test -p 127.0.0.1:19092:19092 \
  -e KAFKA_NODE_ID=1 -e KAFKA_PROCESS_ROLES=broker,controller \
  -e KAFKA_LISTENERS=PLAINTEXT://:19092,CONTROLLER://:29093 \
  -e KAFKA_ADVERTISED_LISTENERS=PLAINTEXT://localhost:19092 \
  -e KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER \
  -e KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT \
  -e KAFKA_CONTROLLER_QUORUM_VOTERS=1@localhost:29093 \
  -e KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1 \
  -e KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0 apache/kafka:4.3.2
cd packages
KAFKA_TEST_BOOTSTRAP=localhost:19092 PYTHONPATH=. python3 -m pytest worker/tests/test_kafka_live.py
docker stop pp-kafka-test
```

PowerShell:

```powershell
cd packages
$env:KAFKA_TEST_BOOTSTRAP = "localhost:19092"; $env:PYTHONPATH = "."
python -m pytest worker/tests/test_kafka_live.py
```

The test creates uniquely named topics with `delete_on_stop` and checks they
are gone afterwards.
