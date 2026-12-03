# Connection wizards

A wizard sets up one connection one question at a time, proves it with a live
check, and saves the same connection the full editor would. Decided in
[ADR-0017](../adr/0017-connection-wizards.md).

Open one from the Connections page: **+ New connection** shows every
connection type. **Guided setup** opens the wizard; **Full editor** opens the
form with that adapter chosen. Nothing is saved before the last step, so
leaving a wizard leaves nothing behind. After saving you land in the full
editor for the new connection (`/connections?edit=<name>`), where `extends`,
pool size, environment overrides and every other key are set.

| Type | Route | Steps | What gates "Next" |
|---|---|---|---|
| ISO 8583 over TCP | `/connections/new/iso8583` | who connects, address, message format, session + health, prove it, review | outbound: a live test (or "save without a passing test"); inbound: the claim check (or "save anyway") |
| payShield HSM | `/connections/new/payshield` | name, address + header, prove it, review | NC answered (or "save without a passing test") |
| NATS | `/connections/new/nats` | what PayProbe does, servers + auth, subjects, review | the server test; inbound: the subject check (or "save anyway") |
| Kafka | `/connections/new/kafka` | what PayProbe does, cluster + security, topics, review | the cluster test, then the topic check ([guide](kafka.md)) |

REST, gRPC and the database probe open the full editor only. The old Kafka
address `/connections/kafka-wizard` redirects to `/connections/new/kafka`.

Every check a wizard runs is read-only: it never creates a topic, a stream or
a subscription, and it never binds the port it checks.

## ISO 8583 over TCP

1. **Who connects.** *PayProbe connects to your host*: PayProbe dials
   host:port and sends requests as an acquirer or terminal would. *PayProbe
   listens*: PayProbe opens a port, your switch or terminal dials it, and a
   participant flow in a network answers.
2. **Address.** Host and port (outbound), or bind host and listen port
   (inbound; `0.0.0.0` listens on every address, port `0` picks a free one at
   start).
3. **Message format.**
   - *Dialect*: a message format from the Message Formats page, or the stock
     ISO 8583:1987 table.
   - *Paste a frame*: hex bytes your host sent, from a capture, a log or a
     terminal tool, starting at the frame's first byte. *Detect the framing*
     tries every preset in the browser; a preset matches when its length
     prefix accounts for every byte after it. One match is selected; several
     are listed to pick from. A `60 …` byte after a binary length is tried as
     a 5-byte TPDU. A frame shorter than its declared length is reported as
     cut short.
   - *Framing presets*: each card draws the first bytes of a 76-byte message
     (length, header or TPDU, MTI, trailer). The twelve presets are the
     server's (`payprobe_common.link_framing.FRAMING_PRESETS`). *Fine-tune the
     framing* opens the same framing editor the full form uses; a framing
     changed there is shown as *custom*.
   - *Correlation data element*: 11 (STAN) on most hosts, 37 (RRN) on some.
4. **Session + health.** Sign-on (0800 / 0810), keep-alive echo interval,
   response timeout; outbound also the health check: *echo* (the sign-on or a
   default 0800), *connect only* (send nothing; for hosts that do not echo),
   or *your message*.
5. **Prove it.**
   - Outbound: *Test now* dials the host, runs the health check and hangs up.
     The result shows every socket event with its first bytes in hex. A
     failure names the step most likely at fault:

     | What the test saw | Step it points at |
     |---|---|
     | connection refused, name does not resolve, no answer to the connect | Address |
     | our frame went out, the host hung up | Message format (framing or length) |
     | our frame went out, no reply | Message format, then the echo message |
     | the host answered, not with a success | Session + health |

     *Save without a passing test* is offered after a failure, for a host the
     orchestrator cannot reach yet. Nothing about it is stored; the review
     and the save message say "not tested".
   - Inbound: *Check the port* runs the claim check below. When a row is an
     error, *Save anyway* is offered: for a port you will free before the
     listener starts, or one an environment overrides. The review says "port
     check failed" and the save message says so; a network start that still
     collides answers 409. A listener is proven only when a client dials it:
     after saving, add a participant on the connection in a network and
     start it.
6. **Review + save.**

## payShield HSM

1. **Name.**
2. **Address + header.** Host, port (often 1500), response timeout, and the
   message header length, which must equal the HSM's setting. PayProbe numbers
   each command in the header (`0001`, `0002`, …) and matches the echoed
   header to its caller. A wrong length makes every command fail or time out.
3. **Prove it.** *Send NC* (diagnostics; changes nothing on the HSM). A pass
   shows the LMK check value and the firmware version: compare the check value
   with the one your key custodians hold. An HSM error code means the HSM
   answered and refused (for example 68, command disabled).
4. **Review + save.**

## NATS

1. **What PayProbe does.** *Sends* (publish / request) or *answers* (a
   responder simulator or a participant flow subscribes).
2. **Servers + auth.** `host:port` or `nats://host:port` (a missing scheme is
   saved as `nats://`), and none / token / NKey seed / `.creds` path. *Test
   servers* connects and authenticates with no subject and no JetStream block,
   and must pass.
3. **Subjects.** Outbound: an optional default subject (no wildcards).
   Inbound: the subjects answered (`*` one token, `>` the rest) and an
   optional queue group, then *Check the subjects* (a clash offers *Save
   anyway*, for a responder you will stop first). Message body (JSON, ISO
   8583, raw bytes) and request timeout.
4. **Review + save.** JetStream (a stream and a durable consumer) is set in
   the full editor afterwards: declaring it creates the stream on the broker.

## The claim check

`POST /connections/claim-check` on the orchestrator, body `{"config": <the
worker-shaped config with "mode": "inbound">}`. It answers
`{"ok": bool, "checks": [{"check", "ok", "level", "detail"}]}`; `level` is
`ok`, `warn` or `error`, and `ok` is false when any row is an `error`.

| Connection | Row | Error when | Warning when |
|---|---|---|---|
| TCP family | `bind host` | the host is not an address of the orchestrator host (proved by binding an ephemeral port on it) | |
| | `held by PayProbe` | a running participant or simulator holds the port on an overlapping host (a wildcard bind overlaps every address) | |
| | `fleet` | | a fleet instance advertises the port (it binds on a flow host) |
| | `free on this host` | a loopback connect to the port is accepted (checked only when no PayProbe piece holds it) | the same, while fleet hosting is live (`NETWORK_FLEET=1` and a flow host heartbeating): the listener binds on a flow host, where the check cannot look |
| | `listen port` | not a number, or outside 0 to 65535 | |
| NATS | `subject <s>` | a running NATS responder on the same server subscribes to `<s>` and neither side has a queue group (the network start would answer 409) | one side has a queue group and the other none, or the groups differ: each receives every message |
| | `subjects` | the connection names no subject | |

An outbound connection, or an adapter other than TCP-family and NATS, gets
`ok: false` with an `error` naming the right tool.

Known limits:

- The check sees what runs **now** in this orchestrator: running participants
  and simulators, and fleet advertisements. A saved simulator that is stopped
  is not checked.
- Subjects are compared by exact name: `auth.*` and `auth.request` are not
  seen as overlapping.
- With fleet hosting, listeners bind on flow hosts; the port probe runs on the
  orchestrator host and does not prove a flow host's port is free, so a local
  holder is reported as a warning there, not an error.
- The network planner's 409 at start time stays the authority. The check
  mirrors its rules for one draft connection.

## payShield detail in Test connection

`POST /connections/test` for a `payshield` connection returns, besides
`ok`, `health: {mode: "NC", healthy, error_code, lmk_check, firmware}` and,
when it passed, `detail: "LMK check <16 hex> · firmware <version>"`. The full
editor shows `detail` in its test toast and in the tooltip of the test badge. The LMK check value is a check
value, not key material.

## Where the code is

| Piece | File |
|---|---|
| Shell, problems list, shared styles, save service, type catalog, picker | `packages/portal/src/app/connections/wizard/` |
| One wizard per type: model (pure, with a spec) and component | `packages/portal/src/app/connections/{iso8583,payshield,nats,kafka}-wizard.*` |
| Claim check, payShield detail | `packages/orchestrator/api/main.py` (`claim_check`, `test_connection`), `packages/worker/adapters/hsm/adapter.py` (`health_check`) |
| Tests | `packages/orchestrator/tests/test_connection_claim_check.py`, the four `*-wizard.model.spec.ts` and `wizard/wizard.model.spec.ts` |

## What the tests prove

| Test | Proves |
|---|---|
| `test_connection_claim_check.py` (20 tests) | refusals; a free port passes; a port held by a participant or a simulator, or by another process, fails (only warns while fleet hosting is live); distinct specific hosts do not collide; port 0; a non-local bind host fails; a fleet advertisement warns; NATS: free subject, the planner's 409 case, shared queue group, mixed groups warn, other server, no subjects; payShield NC detail against the simulator, an unreachable HSM, an HSM error code |
| `iso8583-wizard.model.spec.ts` (14) | the preset list equals the server's names; preset recognition; drawn length prefixes; frame detection for binary2, ascii4, bcd2, STX/ETX/LRC and a TPDU; why nothing matched; every step gate; failure-to-step mapping; the saved config, outbound and inbound |
| `payshield-wizard.model.spec.ts` (3) | gates; the drawn NC frame; the saved header width |
| `nats-wizard.model.spec.ts` (4) | gates; subject syntax; the server probe has no subjects; the saved config has no JetStream block |
| `wizard/wizard.model.spec.ts` (3) | shared checks; every type in the picker, wizards where they exist |

The portal has no unit-test runner installed; the specs were compiled with
`tsc` and run under a small Jasmine-compatible runner on 2026-12-03 (53 passed
with the existing connection and Kafka specs). The twelve wizard presets were
compared with `expand_framing` on the server with defaults applied: no
difference.
