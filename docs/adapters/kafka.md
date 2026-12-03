# Testing a Kafka-based system

PayProbe connects to a Kafka cluster your team already runs. It produces,
sends request/reply messages, waits for events, and stands in for a consumer
(a simulator or a participant flow). It never runs, embeds or reconfigures
the cluster. Decision record: ADR-0015.

The client library is `aiokafka` (`>=0.15,<1`). It is optional. A worker or
orchestrator without it reports the `kafka` adapter as unavailable; the
images install it.

## 1. Create the connection

The quickest way is the **Kafka wizard** (Connections page, button *Kafka
wizard*, or `/connections/kafka-wizard`):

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
| `codec` | `json`, `bytes` or `iso8583` | `json` |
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
Secrets Vault. The connections API returns it in plaintext to authorised
callers, like every connection field, because the orchestrator runs from it.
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

The topics checked are `topic`, every entry of `topics` and `reply_topic`.

## 2. Scenario steps

The constructor's **Kafka (messaging)** target has three actions.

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

## 3. Simulators and participant flows

A **Kafka responder** simulator (Simulators page preset) joins consumer group
`group_id`, decodes each message and matches rules on `topic`, `key`,
`headers.<name>` and `body.<path>`. It answers on the request's reply-topic
header, else the rule's `topic`, else the connection's `reply_topic`. It
copies the correlation header and reuses the request key. A message with no
reply topic is counted and not answered. Chaos (latency, drop, malformed,
partial) works as on every other responder.

A participant flow whose trigger connection is Kafka runs as a Kafka
consumer. The Network Trace records topic, partition, offset and group for
each hop.

Offsets: on its first partition assignment after start, a responder moves to
the end of every partition. Messages produced while no responder ran are
skipped on purpose; their requesters timed out long ago. Later rebalances
resume the group's committed offsets.

## 4. Networks: the topic claim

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

## 5. The Kafka page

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

## 6. What PayProbe leaves on your cluster

| Thing | Left behind? |
|---|---|
| topics PayProbe found | never modified or deleted |
| topics a connection created (`create_topics`) | kept, unless `delete_on_stop: true` |
| created topics' retention | `retention.ms = 3600000` (1 h) unless the spec sets it |
| consumer groups of responders and flows (`payprobe.flow.*`, `payprobe.sim.*`) | stay until the broker expires their offsets (`offsets.retention.minutes`, broker default 7 days); aiokafka has no group delete |
| `request` reply consumers | nothing: no group, no committed offsets |

## 7. Cost and limits

- Every `request` client instance reads **every** reply on the reply topic and
  keeps its own. N load workers at R replies/s read N x R messages/s in total.
  This is what keeps a reply from landing at a sibling worker.
- `consume` opens one consumer per call. It is for functional assertions, not
  for load runs.
- Not supported: Schema Registry, Avro and Protobuf codecs; transactions and
  exactly-once; OAUTHBEARER and GSSAPI SASL.
- Throughput of the aiokafka produce path is not measured yet. Measure your
  load run before quoting a TPS.

## 8. Testing the adapter against a real broker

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
