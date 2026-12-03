# ADR-0016: Reading and writing Avro on Kafka topics, with the team's Schema Registry

**Status:** Accepted (2026-12-03, on David's "5" from the next-improvement list); phases 0 to 5 built the same day, verified against a real `apache/kafka:4.3.2` broker and `confluentinc/cp-schema-registry:8.4.1` with the reference Avro client; host click-through owed (item 17).
**Date:** 2026-12-03
**Deciders:** David (platform owner)

## Context

ADR-0015 gave PayProbe a Kafka adapter family that connects to a cluster the
team already runs. Its codecs are the shared `worker/adapters/messaging/codecs.py`:
`json` (default), `bytes`, `iso8583`. Many payment teams do not put JSON on
their Kafka topics: authorisation events, clearing records and fraud signals
are Avro records whose schemas live in a Schema Registry, and the message
bytes carry a schema id. PayProbe cannot read those messages today (a
`consume` sees five header bytes plus binary), cannot assert on their fields,
and cannot produce a message the team's consumers accept. ADR-0015 listed
"Schema Registry, Avro and Protobuf codecs" as out of scope; this ADR takes the
Avro part.

Evidence gathered before deciding (2026-12-03):

- **The codec layer is synchronous and pure.** `codecs.encode(payload, codec,
  config)` and `codecs.decode(raw, codec, config)` are called from
  `KafkaAdapter._produce_bytes` / `message_view`, `KafkaResponder._handle` and
  the flow responder. A Schema Registry lookup is a network call, so Avro
  cannot live inside these functions as they are.
- **An unknown codec name silently becomes JSON.** `encode` and `decode` fall
  through to the JSON branch for any name they do not know; `codec: "avro"`
  today produces JSON bytes on the wire with no error.
- **fastavro 1.14.0, measured on the Mac in a scratch venv** (5-field payment
  record: string RRN, decimal(12,2) amount, timestamp-millis, nullable MCC,
  uuid): encode 3.7 us per message, decode 3.6 us, 65 bytes. It accepts and
  returns Python types, not JSON types: `"12.34"` for a decimal, an ISO string
  for a timestamp, `"100"` for an int and a `str` for `bytes` are each a
  `TypeError`; an over-scale decimal (`1.234` into scale 2) is a `ValueError`
  (it never rounds); missing fields take the schema default, a missing field
  without one is a `ValueError`; a union of two records picks the matching
  branch; decoding returns `Decimal`, `datetime`, `date` and `UUID` objects,
  none of which `json.dumps` accepts. The conversion between scenario JSON and
  Avro types is therefore the real work of this ADR, not the library.
- **The rule matcher already compares numerically** (`_num_ge` / `_num_le` in
  `messaging/matching.py` use `float()`), so a decimal decoded to the string
  `"1500.00"` still matches `{"gte": 1000}`.
- **Request/reply decodes only the matched reply.** `_route_reply` routes on
  the correlation header and hands the raw message to the waiting `execute`,
  which decodes it; other workers' replies are never decoded. Avro adds no
  decode cost there.
- **The portal keeps an unknown codec on save** (`fromAdapterConfig` casts it,
  `kafkaToAdapterConfig` re-emits it), but the codec dropdown offers only
  JSON / bytes / ISO 8583, and an unmodelled `schema_registry` section rides
  the `extra` passthrough.
- **The Kafka suites never ran in CI.** PR #17's CI installed the worker
  without the `kafka` extra, so every Kafka test module skipped at
  `importorskip("aiokafka")`: worker 735 passed / 17 skipped in CI against 823
  / 12 locally, orchestrator 451 / 4 skipped against 478. ADR-0015 was verified
  locally and against a real broker, not by CI.

## Decision

1. **A codec named `avro`, for the Kafka family only.** It is the
   Schema-Registry-framed Avro every common Kafka client writes: byte 0 is the
   magic byte `0x00`, bytes 1 to 4 the schema id (big-endian unsigned), then the
   Avro binary body. The NATS family refuses `avro` with a clear error.

2. **No silent JSON.** An unknown codec name is refused when an adapter
   connects or a responder or flow responder is built (`ValueError` naming
   the known codecs), for Kafka and NATS. `avro` without `fastavro` installed is refused
   the same way ("install the worker's kafka extra"), never encoded as JSON.

3. **Library: `fastavro>=1.9,<2`**, in the worker's optional `kafka` extra next
   to `aiokafka`, installed in the worker and orchestrator images and the
   offline kit, imported lazily. Registry HTTP goes through `httpx`, the client
   the worker's outbound HTTP already uses (`engine/http_runner.py`, the webhook
   emitter) and both images already install; it joins the `kafka` extra.

4. **The registry is the team's, and read-only to PayProbe.** A connection
   names it in `schema_registry: {url, auth: {username, password} | {token},
   tls: {ca_pem}, timeout_sec}`. PayProbe only reads: `GET
   /subjects/{subject}/versions/latest` and `GET /schemas/ids/{id}`. It never registers, deletes or changes a schema or
   a compatibility setting. No registry is added to PayProbe's compose, and
   nothing is seeded.

5. **Which schema encodes a message.** The value subject of the destination
   topic, `<topic>-value` (the default topic-name strategy), at its latest
   version. It is resolved at connect for the topics PayProbe writes to: an
   adapter's `topic`, a responder's fallback `reply_topic`; any other topic at
   first use. Consumed messages are decoded by the id in their header, so a
   topic PayProbe only reads needs no subject at run time. A connection may
   pin per topic: `avro: {value_subjects: {topic: subject}}` (that subject's
   latest version) or `avro: {schema_ids: {topic: id}}`. A responder encodes
   its reply with the reply topic's value subject.

6. **Cost budget: zero registry calls per message.** One call per subject at
   connect or first use, and one per schema id on first sight; concurrent
   requests for one key share one call; parsed schemas sit in a cache bounded
   at 256 entries; a failed lookup is remembered for 30 s so a registry outage
   is not one call per message. Encode and decode stay in the single-digit
   microseconds measured above.

7. **One value mapping, both directions** (JSON on PayProbe's side):

   | Avro type | Decoded to | Accepted on encode |
   |---|---|---|
   | `decimal` (bytes or fixed) | string with the schema's scale, `"12.34"` | string or number; more digits than the scale is refused, never rounded |
   | `timestamp-millis` / `-micros` | ISO 8601 UTC string | ISO string, or epoch number in the type's unit |
   | `date` | `"YYYY-MM-DD"` | that string, or days since epoch |
   | `time-millis` / `-micros` | `"HH:MM:SS.ffffff"` | that string, or the type's integer |
   | `uuid` | string | string |
   | `bytes`, `fixed` | lowercase hex string | hex string |
   | `int`, `long`, `float`, `double` | number | number, or a numeric string |
   | `boolean` | `true` / `false` | boolean, or `"true"` / `"false"` |
   | `enum` | symbol string | symbol string |
   | `null` union | value or `null` | value or `null` |

   Every decoded body passes `json.dumps` (traces, the load bus and the run
   store carry it), and decode followed by encode with the same schema gives
   the same bytes.

8. **Decoding never raises.** A message without the magic byte, with an
   unknown id, while the registry is unreachable, with a schema type other
   than `AVRO`, or with schema references decodes to `{"error": ..., "hex":
   ..., "schema_id": ...}`. Consumers, responders and reply routing keep
   running; a responder's rules see the error view and fall through to the
   default.

9. **Registry credentials are secrets like any other.** `password` and
   `token` under `schema_registry.auth` are encrypted at rest and listed in the
   Secrets Vault by the existing secret-name rule. A URL carrying credentials
   (`https://user:pass@host`) is refused. TLS always verifies the registry's
   certificate (`tls.ca_pem` adds a private CA). Error text carries the HTTP
   status and the registry's message, capped at 200 characters, never a
   credential.

10. **Test connection and the diagnostics `kafka` layer check the registry**
    when the codec is `avro`, through the shared `kafka_admin.verdict`: the
    registry answers, and every named topic's value subject (or pin)
    resolves, read-only topics included so one rule serves both. A missing
    subject fails; PayProbe never registers one.

11. **CI runs the Kafka suites.** The worker and orchestrator CI jobs install
    the worker with its `kafka` extra, so `aiokafka` and `fastavro` are present
    and the Kafka and Avro tests run instead of skipping.

## Options considered

### Option A: fastavro, own registry client on httpx (chosen)
- Pros: C-accelerated with wheels for the Python versions the images use;
  3.7 / 3.6 us per message measured; no second Kafka client; the registry
  client is three GET endpoints on the HTTP client the worker already uses.
- Cons: the wire framing and the registry client are ours to keep correct; a
  real-registry check against a foreign producer and consumer is required
  (action item 16).

### Option B: the Apache `avro` package
- Pros: the reference implementation.
- Cons: pure Python; the same JSON-type conversion is still needed; no
  advantage that offsets the speed difference on a load path.

### Option C: confluent-kafka's serializers
- Pros: the registry client and wire framing come ready-made.
- Cons: brings librdkafka and a second Kafka client next to aiokafka, a C
  dependency the offline kit has to carry, and its serializer API is tied to
  its own producer.

### Option D: do nothing (use the `bytes` codec)
- Pros: no work.
- Cons: a scenario can neither assert on a field nor produce a message the
  team's consumers accept. Avro topics stay unusable.

## Trade-off analysis

| | A fastavro + own client | B Apache avro | C confluent-kafka | D bytes |
|---|---|---|---|---|
| Per-message cost | 3.7 / 3.6 us measured | pure Python, not measured | C, not measured | none |
| New native dependency | fastavro wheel | none | librdkafka + second client | none |
| Wire framing / registry client | ours (3 GETs) | ours | provided | n/a |
| JSON-type mapping (decision 7) | needed | needed | needed | n/a |
| Usable on real Avro topics | yes | yes | yes | no |

## Consequences

**Easier:** consuming and asserting on the team's Avro events; producing Avro
requests their services accept; a responder answering in Avro; a broken
subject or an unreachable registry shows in Test and Diagnostics before a run.

**Harder:** the value mapping is a contract: a change to it changes what a
scenario asserts against, so it is tested both ways and listed in the guide.
Reviewers hold two more rules: no registry call on a per-message path, and
decoding never raises. Operations gain one optional dependency (`fastavro`).

**Revisit:** if teams need Protobuf or JSON Schema from the registry, the
subject/id plumbing here is reusable and only the body codec changes.

Choices made for David, each changeable: `fastavro`; topic-name subject
strategy as the default; decimals as strings, timestamps as ISO 8601 UTC,
bytes as hex; 256-entry schema cache and 30 s negative cache.

**Out of scope here:** registering or evolving schemas; Avro message keys
(keys stay string / bytes); schemas inline in the connection (registry-less
Avro); Protobuf and JSON Schema; schema references; the registry wire
variants that put an 8-byte id or the id in a header instead of the 5-byte
prefix; Avro on NATS.

## Action items

Gate for every phase: suites per package with `PYTHONPATH=packages` from
`packages/`, with `aiokafka` and `fastavro` installed.

**Phase 0. Dependency and CI**
1. [x] `fastavro>=1.9,<2` and `httpx>=0.27` in the worker's `kafka` extra; worker and orchestrator Dockerfiles, `infra/docker/offline/Dockerfile.orchestrator`, `scripts/offline_build_kit.sh`.
2. [x] `.github/workflows/ci.yml`: worker and orchestrator jobs install `packages/worker[kafka]` (decision 11).
   *Found while implementing:* before this change the Kafka suites never ran in CI. PR #17's worker job reported 735 passed / 17 skipped against 823 / 12 locally, because the worker was installed without the `kafka` extra.

**Phase 1. Codec core**
3. [x] `worker/adapters/messaging/avro.py`: registry client (httpx, read-only, single-flight, bounded cache, negative cache), wire framing, value mapping (decision 7), error views (decision 8).
4. [x] Codec validation in `messaging/codecs.py`: unknown names refused, `avro` refused for NATS and without fastavro (decision 2).
   *Found while implementing:* the check runs when a `KafkaAdapter` / `NatsAdapter` connects and when a `KafkaResponder` / `NatsResponder` is built (a responder validates in `__init__`, an adapter in `connect()`).
5. [x] Tests: mapping table both ways, byte-identical round trip, over-scale refusal, every decode error view, cache and single-flight (call counts), registry auth and URL-credential refusal, against an in-process fake registry.
   `worker/tests/test_avro_codec.py` (19 tests) with the fake registry in `worker/tests/avro_fakes.py`.

**Phase 2. Kafka integration**
6. [x] `KafkaAdapter`: subjects resolved at connect, encode on produce / request, async decode in reply, consume and request paths.
   *Found while implementing (decision 5 was aligned before the first commit):* only the connection's `topic` is resolved at connect; its `reply_topic` needs no subject on the client side because replies are decoded by the id in their header. The pins became per-topic maps because one connection writes to more than one topic (a responder answers on whatever reply topic a request names); there is no version pin. A subject lookup also caches its schema id, so decoding one's own messages costs no second call. A field the schema does not have is dropped on encode, as the reference serializer does: a misspelt field that has a default is not an error.
7. [x] `KafkaResponder` and `KafkaFlowResponder`: decode requests, encode replies with the reply topic's subject; trace hops carry `schema_id`.
   *Found while implementing:* a responder resolves its fallback `reply_topic` at start. A reply that does not fit the reply topic's schema is not sent: it counts in `errors` and the requester times out. Step assertions compared `"5000.00" >= 1000` as a `TypeError` (false); `BaseAdapter._evaluate` now compares numerically when both sides parse as numbers, as the flow runner and the messaging matcher already did.
8. [x] Tests: produce/consume/request round trips through the fake cluster and fake registry; responder rules on decoded Avro fields; an undecodable message keeps the consumer alive.
   `worker/tests/test_kafka_avro.py` (11 tests), including a participant flow answering Avro end to end. *Found while implementing:* a flow's downstream calls carry the business correlation id in the body field `correlation.field` (default `correlation_id`); on an Avro topic that field is dropped unless the schema has it, so set `correlation.field` to a schema field (for example `rrn`) to keep hops correlated in the Network Trace.

**Phase 3. Test connection and diagnostics**
9. [x] `kafka_admin`: registry reachable + value subject per named topic in `probe` / `verdict` when the codec is `avro` (decision 10).
   *Found while implementing:* `probe()` stops at the first `RegistryUnreachable` so an unreachable registry costs one timeout, not one per topic; the negative cache keeps the exception class. Every named topic's subject is checked, read-only topics included, so a topic read under another naming strategy needs a pin to pass Test.
10. [x] Tests: missing subject fails, unreachable registry fails, both in Test and in the diagnostics layer.
   `orchestrator/tests/test_kafka_avro_admin.py` (6 tests); `scenario-service/tests/test_kafka_connection.py` proves the two-level `schema_registry.auth` password and token are encrypted on disk, decrypted for the orchestrator and listed in the Secrets Vault. *Found while implementing:* a config error must not echo the URL (a `https://user:pass@host` URL is the refused case); errors and the reported `url` are redacted, and a bad `ca_pem` is a failure, not an exception.

**Phase 4. Portal**
11. [x] Connection editor: codec "Avro (Schema Registry)", registry URL, auth, CA, subject / version pin.
12. [x] Kafka wizard: Avro codec with the registry fields on the topics step; the topic check covers the subjects.
13. [x] Adapter catalog entry text; `npm run build` and `format:check`.
   `npm run build`: 0 errors, the same 11 warnings as before this change (all pre-existing), initial bundle 545.53 kB (+0.31 kB). `format:check` clean. Model specs (`connection.models.spec.ts`, `kafka-wizard.model.spec.ts`) 29 passed through a local runner; the portal has no test runner on this machine.

**Phase 5. Docs and real-environment check**
14. [x] `docs/adapters/kafka.md` Avro section (connection keys, mapping table, errors, cost); README adapter row; CLAUDE.md ADR count and optional deps; ATLAS; ADR-0015 status line points here.
15. [x] Memory note and operate skill.
16. [x] Real registry + broker (throwaway containers, removed afterwards): a foreign Avro producer's messages decode in PayProbe, and PayProbe's messages decode in a foreign Avro consumer; header layout and API paths taken from the running registry.
   2026-12-03, throwaway containers on one Docker network, removed afterwards with their images. The reference client (`confluent-kafka` 2.16.2 `AvroSerializer`, auto-registering) produced a record; PayProbe consumed and decoded it, and its own encoding of the same values was byte-identical (38 bytes, schema id 1 in the header). PayProbe produced; the reference `AvroDeserializer` decoded it. Request/reply through a PayProbe responder with Avro both ways: two concurrent requests in 16 ms. Test connection: passes with both subjects, fails naming a missing subject, fails on an unreachable registry. 13 checks, all passed.
   Not verified: registry basic and bearer auth and a private CA ran only against the in-process fake (the real registry was plain http without auth); the worker and orchestrator images and the offline kit were not rebuilt with `fastavro`; the check script was a scratch file, so the real-registry check is not repeatable from the repository (the fake-registry suites are).
17. [ ] Host click-through of the portal surfaces (owed to David).
