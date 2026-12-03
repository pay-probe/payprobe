# ADR-0015: Kafka as a messaging adapter family, beside NATS

**Status:** Accepted (2026-12-02, on David's "next ADR is Kafka"); phases 0 to 6 built 2026-12-02/03, verified against a real `apache/kafka:4.3.2` broker; host click-through owed (item 17). The Avro codec with a Schema Registry, out of scope here, is ADR-0016.
**Date:** 2026-12-02
**Deciders:** PayProbe maintainers (David + reviewers)
**Extends:** ADR-0006 (NATS: broker-mediated, port-less participants, the broker is infrastructure).

## Context

PayProbe can act as either side of a NATS conversation (ADR-0006) but cannot
produce to, consume from, or answer on an Apache Kafka topic. Kafka is the
most common event backbone in card processing stacks that are not on NATS:
authorization events, clearing and settlement notifications, fraud scoring
pipelines and request/reply bridges written with Spring Kafka. A team whose
switch talks Kafka cannot model it in PayProbe today. All facts below were
verified against `main` (`01754f3`) on 2026-12-02.

### What NATS already built, and how much of it is NATS-specific

| Piece | Size | Kafka needs |
|---|---|---|
| `worker/adapters/nats/adapter.py` (client: publish / request / js_publish) | 308 lines | Same shape: produce / request / consume |
| `worker/adapters/nats/codecs.py` (json / bytes / iso8583 payload codecs) | 139 lines | Identical. Nothing in it is NATS-specific |
| `worker/adapters/nats/responder.py` (rules, chaos, stats, peers; rule matcher `_match_condition` / `_dig`) | 351 lines | Same surface; the matcher is identical |
| `worker/adapters/nats/flow_responder.py` | 92 lines | Same shape |
| Registry, step catalog, connection allow-list | 3 sites | One line each |
| `orchestrator/api/main.py` runtime | 13 code sites | Simulator kind, flow-responder dispatch, protocol tag, endpoint display, planner claim, five network-map subject lookups, playground client config, playground raw-adapter list |
| `orchestrator/api/main.py` admin + `nats_admin.py` | 6 routes, 225 lines | Kafka has its own admin vocabulary (topics, groups, lag) |
| `orchestrator/api/diagnostics.py` | `_conn_endpoint`, the inbound-port skip, a `nats` layer | A `kafka` branch in each |
| MCP tools | 8 tools | Kafka admin tools |
| Tests | 4,809 lines over 3 suites | Similar |

An earlier estimate in chat (2026-12-02) counted "about 106" NATS references
in `main.py`; that was grep hits including comments. The real number of code
sites is 13 runtime sites plus the admin routes, and several are already
duck-typed (`_piece_live` uses `listening()`, the network map reads a
responder's `subjects` attribute). The shared-code refactor is small.

### Kafka is not NATS with another name

1. **No built-in request/reply.** NATS has reply inboxes; Kafka has topics only.
   The common convention (Spring Kafka `ReplyingKafkaTemplate`) is two headers:
   `kafka_replyTopic` names where to answer, `kafka_correlationId` carries an
   opaque id the responder copies back verbatim. A requester must consume the
   reply topic and match replies to waiting requests itself.
2. **Consumer groups replace queue groups, with different edges.** Members of
   one group share the topic's partitions; two different groups each receive
   every message. A group is balanced only up to the partition count: with 3
   partitions, a 4th member is joined but idle. There is no group-less
   subscriber on the responder side the way NATS has a plain `subscribe`.
3. **Readiness takes a group join.** Measured on 2026-12-02 against a
   single-node `apache/kafka:4.3.2`: a new consumer in a new group was assigned
   its 3 partitions 0.44 s after `start()`. NATS subscribes in milliseconds.
4. **Offsets persist.** A consumer group's committed offsets outlive the
   process (broker default `offsets.retention.minutes` = 7 days). A responder
   that rejoins its group resumes where it left off, including requests whose
   requesters timed out long ago.
5. **Disk is the limit.** A topic keeps messages for its retention period
   whether or not anyone reads them. A load test that produces 1,000 msg/s
   writes 3.6 million messages an hour.

### What was verified before this ADR names a library

`aiokafka` 0.15.0 installed on the local Python 3.13 from a binary wheel
(`cp313-macosx_11_0_arm64`, C record parsers compiled in, no build step) and
on Linux it ships manylinux wheels. Against `apache/kafka:4.3.2` (KRaft,
single node, standalone container, removed afterwards) on 2026-12-02 it did:
`describe_cluster`, `create_topics` with `retention.ms`, `describe_topics`,
`list_consumer_groups`, `list_consumer_group_offsets`, `delete_topics`;
manual partition assignment with `seek_to_end` and `position`; produce with
`acks=all` and headers; consume with headers intact; `offsets_for_times`.
Its admin client has **no** consumer-group delete. Its SASL mechanisms are
PLAIN, SCRAM-SHA-256, SCRAM-SHA-512, GSSAPI and OAUTHBEARER.

### Forces

- **Invariants need a Kafka reading, not an exemption**: port planning (#4),
  stop-ownership (#5), single `port` (#7), secrets (#8).
- **Nothing synthetic in the product.** The NATS precedent seeds a default
  `nats-servers` entry on every boot (`seed_default` in
  `scenario-service/api/main.py`); Kafka must not repeat that.
- **No second copy of shared code.** Codecs and the rule matcher are
  byte-for-byte reusable; copying them into `kafka/` would start the drift
  that invariant #3 describes for the tool layer.
- **One event loop.** The worker and orchestrator run one asyncio loop
  (uvloop). A client that runs its own threads (librdkafka) adds a second
  concurrency model to a process that has one.

## Decision

1. **Kafka is a first-class adapter family** in
   `packages/worker/adapters/kafka/`: `KafkaAdapter` (client),
   `KafkaResponder` (rules-driven simulator), `KafkaFlowResponder`
   (participant flow trigger), registered lazily under adapter key `kafka`.
   The broker is infrastructure PayProbe connects to; PayProbe never runs,
   embeds or reconfigures it.
2. **Client library: `aiokafka>=0.15,<1`**, an optional dependency imported
   only inside the connect functions, so its absence means "adapter
   unavailable", never an import crash, and the Kafka test suites skip.
   Declared wherever `nats-py` is: `worker/pyproject.toml` optional deps,
   `worker/Dockerfile`, `orchestrator/Dockerfile`,
   `infra/docker/offline/Dockerfile.orchestrator`.
3. **Shared broker code moves once** to `worker/adapters/messaging/`:
   `codecs.py` (unchanged) and `matching.py` (`match_condition`, `dig`). NATS
   imports them from there; `nats/codecs.py` is deleted, not kept as a shim.
   The NATS suites are the gate for the move.
4. **Connection shape** (`adapter: "kafka"`, rides `ConnectionDraft`'s
   `extra="allow"` and the override matrix):

   | Key | Meaning | Default |
   |---|---|---|
   | `host`, `port` | one bootstrap broker (invariant #7: one port) | `127.0.0.1`, `9092` |
   | `bootstrap_servers` | list, wins over host/port | none |
   | `topic` | default topic for produce / request / responder | none |
   | `topics` | responder topics (list) | `[topic]` |
   | `reply_topic` | where `request` waits; the responder's fallback reply topic | none |
   | `group_id` | responder consumer group | see #8 |
   | `codec` | `json`, `bytes`, `iso8583` | `json` |
   | `acks` | `all`, `1`, `0` | `all` |
   | `request_timeout_sec` | request and consume wait | `2.0` |
   | `headers` | static headers on every produce | `{}` |
   | `reply_headers` | `{correlation, reply_topic}` header names | `{"correlation": "kafka_correlationId", "reply_topic": "kafka_replyTopic"}` |
   | `create_topics` | `{partitions, replication_factor, retention_ms, retention_bytes}`: create `topic` / `reply_topic` if missing | absent: never create |
   | `delete_on_stop` | delete topics this connection created | `false` |
   | `security_protocol` | `PLAINTEXT`, `SSL`, `SASL_PLAINTEXT`, `SASL_SSL` | `PLAINTEXT` |
   | `sasl_mechanism` | `PLAIN`, `SCRAM-SHA-256`, `SCRAM-SHA-512` | `PLAIN` |
   | `auth.username`, `auth.password` | SASL credentials; `password` is encrypted at rest and masked (existing `password` rule, invariant #8) | none |
   | `tls.ca_pem` | extra CA certificate (PEM text) trusted on top of the system store | none |

   TLS verification is always on. There is no "skip verify" key.
5. **Client actions.**
   - `produce` (alias `publish`; any unknown verb is `produce`): send one
     message to `topic` (payload `topic` overrides), awaiting the broker ack
     per `acks`. Payload control keys `topic`, `key`, `headers`, `partition`,
     `timeout` are stripped from the body. Response: `topic`, `partition`,
     `offset`, `timestamp`.
   - `request`: produce with a fresh correlation id (32 hex chars, UTF-8) in the
     correlation header and `reply_topic` in the reply-topic header, then wait
     up to `timeout` for a reply carrying the same correlation bytes. Response
     adds `data` (decoded reply), `reply_key`, `reply_headers`. A timeout fails
     the step with `TimeoutError: no reply within N s on <reply_topic>`.
   - `consume`: wait up to `timeout` for the first message on `topic` whose
     `{key, headers, body}` satisfies `match` (the responder rule vocabulary:
     `eq`, `prefix`, `contains`, `in`, `regex`, `gte`, `lte` on dotted
     paths). Reading starts at `since_ms` (payload) or, by default, at
     `max(connect time, now - 30 s) - 2 s` clock-skew allowance, found with
     `offsets_for_times`, so an event the previous step caused is not missed.
     This is the action for "the switch must emit an `auth.completed` event".
6. **Reply routing, the correctness core.** Each `KafkaAdapter` instance owns
   one reply consumer with **no consumer group**, manually assigned every
   partition of `reply_topic` and positioned at the end with an awaited
   `position()` inside `connect()`, before the first produce can happen.
   A background task resolves waiting requests by correlation bytes; replies
   for ids this instance does not wait on are ignored, and replies for ids
   it already timed out on are counted in `late_replies()`.
   - Right instance: every instance reads every reply and keeps only its own,
     so N load workers on one connection never steal each other's replies
     (a shared reply group would).
   - Ready before first produce: the seek is awaited in `connect()`.
   - Nothing left on the broker: no group, no committed offsets.
   - **Cost:** each instance reads the whole reply stream. N workers at R
     replies/s read N x R messages/s in total. Written in the docs; a
     reply-partition pin (`kafka_replyPartition`) is the revisit if it bites.
7. **Responder.** `KafkaResponder` consumes `topics` in consumer group
   `group_id`, decodes with the codec, matches rules (`topic`, `key`,
   `headers.<name>`, `body.<path>`), applies chaos (latency, drop, malformed,
   partial) exactly like `NatsResponder`, and answers by producing to the
   request's reply-topic header, else the rule's `topic`, else the
   connection's `reply_topic`, copying the correlation header verbatim and
   reusing the request key. No reply topic found means a consume-only message
   (counted, not answered). Offsets: on the **first** assignment after
   `start()` every partition is moved to its end, so stale requests from an
   earlier run are skipped; later rebalances resume committed offsets
   (auto-commit on). `start()` waits up to `ready_timeout_sec` (15 s) for the
   first join and does not fail when it expires. `port` is `None`;
   `listening()` is true once joined; `peers()` lists one row per assigned
   partition, so an idle member (more members than partitions) shows zero
   rows.
8. **Planning: the Kafka reading of invariant #4.** A Kafka participant
   claims `(bootstrap, topic, group_id)`, port-less like NATS.
   - A flow without an explicit `group_id` gets `payprobe.flow.<flow_id>`, so
     the instances of one flow share a group and split partitions.
   - Two **different** flows claiming the same `(bootstrap, topic)` where
     either has no explicit `group_id` is a **409** before anything starts:
     each would sit in its own group and both would answer every request.
   - Explicit groups: the same group across flows is legal load-balancing;
     different explicit groups are legal deliberate fan-out.
   - More instances than partitions is not checked at plan time (the
     planner makes no broker call); the idle members show zero partitions
     in Live Sessions. Documented limitation.
   - Saved simulators get `payprobe.sim.<simulator_id>` when no group is set.
9. **Stop-ownership (invariant #5).** A responder leaves its group on stop
   (commits, then leaves). Nothing deletes consumer groups: aiokafka has no
   API for it and the broker expires offsets after
   `offsets.retention.minutes`. A connection deletes only topics it created,
   and only with `delete_on_stop: true`. Topics found on the broker are never
   modified. A topic PayProbe creates without `retention_ms` gets
   `retention.ms = 3600000` (1 h) so a load test cannot fill a disk.
10. **Orchestrator: one broker vocabulary, not two.** The network map and
    endpoint display move from NATS subjects to **broker channels**:
    `nats:<subject>` and `kafka:<topic>` keys from one helper
    (`_broker_channels_of(cfg)` for configs, a responder's `channels()` for
    live pieces). The planner checks the subject claim (NATS) and the topic
    claim (Kafka) in the same pre-start loop.
11. **Admin is addressed by connection name, not a new registry.**
    `GET /kafka/cluster?connection=<name>` (brokers, controller, topics
    count), `GET/POST/DELETE /kafka/topics`, `GET /kafka/groups` (with
    per-partition lag = end offset minus committed offset). No `kafka-servers`
    store and nothing seeded on boot. Creating or deleting a topic here is an
    explicit operator action. MCP exposes the same five operations.
12. **Diagnostics.** `_conn_endpoint` learns Kafka (first bootstrap broker,
    default port 9092); inbound Kafka connections skip the local-port probe
    like NATS; a `kafka` layer checks, per Kafka connection: bootstrap
    reachable (metadata) then `topic` and `reply_topic` exist (with
    partition counts).
13. **No Kafka broker in the PayProbe stack.** PayProbe is a producer,
    requester and consumer against Kafka clusters that already exist outside
    it (decided by David on 2026-12-02: "at this stage i want to make without
    kafka service"). Nothing is added to `infra/docker/`. Unlike ADR-0006,
    there is no bundled cluster to chaos-test; the opt-in real-broker tests
    run against any reachable cluster or a throwaway test container.
14. **Load runs.** A Kafka connection is a load target like any other
    (`produce` for throughput, `request` for round-trip latency); the
    ADR-0009 `external: true` refusal applies unchanged. The outcome
    classifier learns aiokafka's connection-error text.
15. **Portal.** The step catalog gets a `kafka` target (produce / request /
    consume); the connection editor gets Kafka fields; the adapter catalog
    page, the simulator presets and the playground learn `kafka`; a Kafka
    page shows cluster, topics (create/delete) and groups with lag.

## Options considered

### Option A. First-class adapter family on aiokafka, against existing external clusters (chosen)

**Pros:** one asyncio loop, no threads; same family layout as NATS so every
orchestrator seam already exists; wheels for Python 3.11 to 3.13; verified
against Kafka 4.3.2. **Cons:** pure-Python produce path is slower than
librdkafka at very high rates (not measured here; measure before claiming a
TPS); one more optional dependency.

### Option B. Same family on confluent-kafka (librdkafka)

**Pros:** the fastest Python client; full feature set incl. consumer-group
delete. **Cons:** runs librdkafka's own threads beside the event loop; its
asyncio producer is the newer API surface; a native wheel per platform; the
admin and consumer APIs are callback/thread shaped, so every call needs a
bridge into the loop. Revisit only if a measured load run shows aiokafka is
the bottleneck.

### Option C. Reach Kafka through an existing adapter (HTTP REST proxy, or the generic `mcp` adapter)

**Pros:** no new code. **Cons:** cannot model consumer groups, partitions,
headers or request/reply correlation; traces show the proxy, not the
broker; every user has to run a REST proxy PayProbe exists to make
unnecessary. Rejected, as ADR-0006 rejected the bridge for NATS.

### Option D. A shared reply consumer group for `request`

**Pros:** each reply read once. **Cons:** the group gives a reply's
partition to whichever instance owns it, not to the one waiting for it, so
with two or more load workers most requests time out. Rejected; Decision 6
pays the read cost instead.

### Option E. Do nothing

Teams on Kafka keep building their own harness. Rejected: Kafka is the most
common broker in the stacks PayProbe targets.

## Trade-off analysis

| Axis | A (aiokafka) | B (confluent-kafka) | C (bridge) |
|---|---|---|---|
| Concurrency model | event loop only | loop + librdkafka threads | event loop |
| Fidelity (groups, headers, request/reply) | full | full | none |
| Install | wheel, optional | native wheel, optional | nothing |
| Throughput ceiling | lower, unmeasured | highest | proxy-bound |
| Group cleanup | expires on broker | deletable | n/a |

The deciding axis is the concurrency model: the worker's one-loop design
(ATLAS, "Single asyncio event loop") is what keeps a load worker
predictable, and Option B is the only option that breaks it. The throughput
cost is unmeasured and is the explicit revisit trigger.

## Consequences

- **Easier:** testing Kafka-based switches end to end (request/reply and
  emitted-event assertions) against the cluster the team already runs; one
  broker vocabulary in the map for both NATS and Kafka.
- **Harder:** two claim rules (subjects and topics) in the planner and its
  error messages; every reviewer must keep reply routing group-less.
- **Operations:** PayProbe runs nothing new; the consumer groups its
  responders join stay on the team's cluster until offsets expire
  (`offsets.retention.minutes`), named `payprobe.flow.*` / `payprobe.sim.*`
  so the cluster's owner can see whose they are.
- **Revisit:** reply-partition pinning if the N x R read cost shows in a
  load run; plan-time partition-count check; OAUTHBEARER and GSSAPI;
  Schema Registry / Avro and Protobuf codecs; transactions and exactly-once.
- **Choices made for David, reversible:** aiokafka over confluent-kafka;
  Spring header names as defaults; admin addressed by connection instead of
  a registry; the 1 h default retention; `consume` lookback 30 s.

**Out of scope here:** a bundled Kafka cluster in `infra/` (removed from
this ADR on 2026-12-02 by David's decision, see Decision 13); Schema Registry and Avro/Protobuf codecs; Kafka
transactions and exactly-once; Kafka Connect and Streams; Kafka as
PayProbe's internal bus (Redis stays, as `docs/architecture/overview.md`
records); OAUTHBEARER and GSSAPI SASL.

## Action items

Gate for every phase: suites per package with `PYTHONPATH=packages` from
`packages/`; NATS suites green after the shared-code move; one real
round trip against a real broker (a throwaway `apache/kafka:4.3.2`
container, removed afterwards).

**Phase 0. Shared code, dependency, infrastructure**
1. [x] Move `nats/codecs.py` and the responder matcher to `worker/adapters/messaging/`; NATS imports from there; NATS suites green.
   *Found while implementing (2026-12-02):* the matcher lived privately in the NATS responder (`_match_condition`, `_num_ge`, `_num_le`, `_dig`); it moved verbatim to `messaging/matching.py`, and the NATS responder and adapter both import it. NATS suites unchanged and green.
2. [x] `aiokafka>=0.15,<1` in `worker/pyproject.toml` (optional `kafka` extra), `worker/Dockerfile`, `orchestrator/Dockerfile`, `infra/docker/offline/Dockerfile.orchestrator`.
3. ~~A 3-node cluster under a `kafka` compose profile.~~ Removed 2026-12-02 by David's decision (Decision 13): PayProbe connects to existing clusters only.

**Phase 1. Client adapter**
4. [x] `worker/adapters/kafka/adapter.py`: produce / request / consume, reply consumer (Decision 6), topic creation with ownership (Decision 9), SASL/TLS (Decision 4); registered in `registry.py`.
   *Found while implementing:* aiokafka's `NewTopic` rejects `replication_factor=-1` (broker default), so the default is `min(3, brokers)` from `describe_cluster`. `consumer.partitions_for_topic` returns `None` for a topic the consumer is not assigned, so the reply consumer reads partitions from cluster metadata instead.
5. [x] `kafka` in `_ALLOWED_ADAPTERS` (`scenario-service/api/connection_store.py`) and a `kafka` `TargetSpec` in `scenario-service/models/catalog.py`.
   *Found while implementing:* an unbound NATS step resolved its default connection by the ISO 8583 target key (`_target_type_key` mapped every messaging target to `tcp_iso8583`), and the constructor's connection picker listed ISO connections for NATS steps. Both fixed for NATS and Kafka.
6. [x] Diagnostics `_conn_endpoint` + inbound skip; outcome classifier patterns (`worker/engine/load/outcomes.py`); playground raw adapters + client config (`orchestrator/api/main.py`).
7. [x] Tests: `worker/tests/test_kafka_adapter.py` (fake client: routing to the right instance, late replies, positioning before produce, control keys, topic ownership) and an opt-in real-broker test gated on `KAFKA_TEST_BOOTSTRAP`; secret masking of `auth.password` in scenario-service.
   *Found while implementing:* the Secrets Vault listed only top-level secret fields, so a nested `auth.password` (and NATS `auth.token`) was encrypted at rest but missing from the vault. `secret_refs` now walks nested dicts and reports field paths. The connections API itself returns configs to authorised callers unmasked by design; that was not changed.

**Phase 2. Responder and simulator**
8. [x] `worker/adapters/kafka/responder.py` (Decision 7); `kind: "kafka"` in `_responder_for`; default `payprobe.sim.<id>` group.
9. [x] Tests: rules, reply header copy, chaos, first-assignment seek, stats/peers; real-broker round trip adapter to responder.

**Phase 3. Flows and networks**
10. [x] `worker/adapters/kafka/flow_responder.py`; dispatch in `_build_flow_responder`; protocol tag; `kafka` downstream kind in `flow_mixin.py`.
   *Found while implementing:* the fleet `flow_host` built a TCP responder for every placement, NATS included, and reported a port-less instance as `down`. It now builds the NATS or Kafka responder and treats `listening()` as up.
11. [x] Broker channels (Decision 10) in `_piece_endpoint` and the network map; topic claim + 409 in the network-flow planner (Decision 8).
12. [x] Tests: planner 409 / legal cases; map edges by topic; flow responder trace hop fields.

**Phase 4. Admin, diagnostics layer, MCP, portal**
13. [x] `orchestrator/api/kafka_admin.py` + routes (Decision 11); `kafka` diagnostics layer (Decision 12).
14. [x] MCP tools + `gen_catalog.py`.
15. [x] Portal: connection fields, adapter catalog entry, simulator preset, playground, Kafka page; `ng build` green on the Mac.
   *Found while implementing (2026-12-03):* a new connection draft switched to NATS or Kafka kept the blank form's port 7000 and saved it. On an unsaved draft, switching the adapter now moves a port that still holds one of those defaults (7000, 4222, 9092) to the new adapter's default; any other port, and every saved connection's port, is kept. Also: the scenario category presets gained "Kafka", and the catalog accent changed from `#231f20` (near-black, unreadable on the dark canvas) to `#ff7b72`. `npm run build` green (same 11 pre-existing warnings), `npm run format:check` clean, `connection.models.spec.ts` Kafka cases compiled and run outside Karma (the portal has no test runner).

**Phase 5. Docs**
16. [x] README (adapter table, simulator table, ADR list), CLAUDE.md (ADR count, optional deps, invariant #4 wording), ATLAS, `docs/adapters/kafka.md`.
17. [ ] Host click-through of the portal surfaces (owed to David), including the Kafka wizard (Phase 6).

**Phase 6. Connecting to an existing cluster (added 2026-12-03 on David's "3": fix Test, then a wizard)**
18. [x] Test connection for `kafka` is read-only: cluster metadata and topic existence through `kafka_admin`, never `connect()` (which honours `create_topics`); it names what is missing (brokers, `topic`, `reply_topic`, inbound `topics`) and refuses a connection with no address. One verdict function shared with the diagnostics `kafka` layer.
   *Found while implementing (2026-12-03):* the diagnostics `connections` and `providers` layers and the MCP `test_connection` tool all call `POST /connections/test`, so before this change a diagnostics pass or an agent's connection test on a Kafka connection with `create_topics` created topics on the team's cluster (the generic path ran the adapter's `connect()`). `test_connection_test_never_creates_topics` fails on the old path (measured: the fake cluster gained both topics).
19. [x] Test can return the cluster's topic names on request (`list_topics: true`, capped), for a picker; diagnostics, MCP and agents never receive the list.
20. [x] Portal: a Kafka connection wizard at `/connections/kafka-wizard` (direction, cluster + security with a required Test, topics picked from the live list or typed, review + save once); the Connections page opens a saved connection from `?edit=<name>`.
   *Built:* `connections/kafka-wizard.{model,component}.ts`; the model maps onto the ordinary `Connection` and the editor's `toAdapterConfig`, so the wizard saves what the editor would. `kafka-wizard.model.spec.ts` 7 cases, compiled and run outside Karma. Needed one small backend change after all (item 19), because a topic picker before saving needs the topic list of an unsaved config.
21. [x] Docs: `docs/adapters/kafka.md` section 1, the operate skill; wizard added to the owed click-through (item 17).

**Verification (2026-12-03).** Fake-cluster suites: `test_kafka_adapter.py`,
`test_kafka_responder.py`, `test_kafka_flow_responder.py` (worker),
`test_kafka_orchestration.py`, `test_kafka_admin.py` (orchestrator),
`test_kafka_connection.py` (scenario-service). Real broker (throwaway
single-node `apache/kafka:4.3.2`, removed afterwards): `test_kafka_live.py`,
2 passed (adapter produce, 10 concurrent requests, consume with match, topic
cleanup; adapter to `KafkaResponder` round trip over 3 partitions), plus the
admin functions by hand on 2026-12-02 (overview, create with 1 h retention,
list, group lag committed 1 / end 3 / lag 2, diagnostics probe, delete).
Suites per package, HEAD `01754f3` versus this change (2026-12-03): worker
785 passed / 10 skipped to 823 passed / 12 skipped (the 2 live tests skip
without `KAFKA_TEST_BOOTSTRAP`); orchestrator 453 to 472; scenario-service 364
to 368; mcp-server 172 to 172. `test_socket_registry.py::
test_drop_unregisters_then_reconnect_reregisters` is a pre-existing timing
flake (4 of 10 runs fail with the file alone; neither it nor the TCP adapter
changed). Not measured: produce throughput under a load run. Not run against a real
broker: SASL (PLAIN, SCRAM) and TLS with `tls.ca_pem`; the real broker was
PLAINTEXT, so those paths are covered only by the option mapping in
`client_opts` and its unit tests. `${key.NAME}` in `auth.password` is not
resolved for scenario runs or participant flows (connections attach after
test-data resolution); the guide says to store the value itself.
