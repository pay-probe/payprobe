# ADR-0017: Guided connection wizards for every type, in one shell

**Status:** Accepted (2026-12-03, on David's "A1, B1, C 1,2,3, D1" after the mockups); phases 1 to 4 built the same day; host click-through owed (item 14).
**Date:** 2026-12-03
**Deciders:** David (platform owner)

## Context

The connection editor (`portal/src/app/connections/connections.component.*`)
is one 2,200-line form that serves eight adapter types. A TCP / ISO 8583
connection alone has more than 30 fields across direction, address, dialect,
framing, correlation, session, keep-alive and health check. Getting framing
wrong is the usual first failure, and the form gives no order to fill it in.

ADR-0015 #20 built a Kafka wizard (`/connections/kafka-wizard`): four steps,
each gated by a read-only live check, saving the same `Connection` the editor
saves. David's verdict: "the connection wizard is the most reliable way to be
sure that all configuration is done correctly when the form is confusing", so
he asked for the same on the other types.

Evidence gathered before deciding (2026-12-03), from `POST /connections/test`
in `orchestrator/api/main.py`:

| Type | What the test proves today |
|---|---|
| TCP (outbound) | connect, health check, and `health` + `wire` (every open / tx / rx / close with the first bytes as hex and timing), plus a disconnect hint |
| TCP (inbound) | nothing useful: the probe dials the bind address as a client |
| payShield | sends `NC` and reports pass / fail only; the LMK check value and firmware are parsed by `_parse_action_result` but not returned |
| NATS | connect + auth; NATS has no subject catalog to pick from |
| gRPC, DB probe | channel ready / ping only |
| HTTP | GET on the base URL or `health_path` |

The network planner already refuses a NATS subject claimed twice without a
queue group (409) and a port claimed twice, but only inside one network plan,
when the network starts. Nothing tells the author of a new inbound connection
that a running participant or simulator already holds its port or subject.

Mockups (type picker, ISO 8583 format step, ISO 8583 live-test step, per-type
plan) were shown on 2026-12-03 and David picked the options below.

## Decision

1. **One wizard shell** (`portal/src/app/connections/wizard/`): a presentational
   `pp-wizard-shell` (page header, back link, step strip, footer navigation),
   one shared stylesheet, `pp-wizard-problems`, and shared pure helpers
   (`slugName`, the name check). Each type adds a pure model file (form state,
   step gates, mapping onto `Connection`) and a component that fills the shell.
   The Kafka wizard moves into the shell with its behaviour unchanged.
2. **One route pattern**: `/connections/new/<type>` with `iso8583`,
   `payshield`, `nats`, `kafka`. The old `/connections/kafka-wizard` redirects
   to `/connections/new/kafka`.
3. **Entry point**: "+ New connection" opens a type picker grouped by family
   (card networks and hosts, APIs, messaging). Each card offers *Guided setup*
   when a wizard exists and *Full editor* always. The separate "Kafka wizard"
   header button goes. REST, gRPC and DB probe open the full editor only
   (David's C excluded them).
4. **Same save path as the editor.** A wizard builds an ordinary `Connection`
   and saves it with `ConnectionsService.save`, so `toAdapterConfig` stays the
   one emitter. Nothing is saved before the last step. After saving, the user
   lands in the full editor (`?edit=<name>`) where `extends`, pool size,
   environment overrides and other keys are set.
5. **A live check gates the "prove it" step.** Outbound TCP and payShield may be
   saved without a passing test (the host is often not reachable from the
   orchestrator yet); the review step then says "not tested" in a warning.
   Nothing is stored about it: a test result is a moment, not a property of
   the connection.
6. **`POST /connections/claim-check`** (orchestrator, read-only): for an
   inbound TCP connection it reports whether a running participant, simulator
   or fleet instance holds the port, whether something else accepts
   connections on it on the orchestrator host (a loopback connect, nothing
   binds the port), and whether the bind host is a local address. For an
   inbound NATS connection it applies the planner's rule to the running NATS
   responders: the same subject on the same server with no queue group on
   either side is a conflict; one side without a queue group is a warning.
   It answers `{ok, checks: [{check, ok, level, detail}]}` and never raises.
7. **payShield test returns what NC said**: the adapter's health check records
   `error_code`, `lmk_check` and `firmware` in `last_health`, and the test
   endpoint returns them in `health` and as `detail`. The LMK check value is
   a check value, not key material.
8. **Paste a frame** (ISO 8583 format step): a pure portal function tries every
   framing preset against a hex frame captured from the host and proposes the
   ones whose length prefix matches the frame's size. A suggestion only; the
   user picks.
9. **Failures point at a step**: a pure function maps a failed TCP test (no
   reply, closed after our frame, refused, timeout) to the wizard step most
   likely at fault, next to the backend's own hint.

## Options considered

### Structure

- **A: one shell, a step file per type (chosen).** The step strip, problems
  box, navigation and save exist once; a new type costs one model and one
  component. Kafka has to be moved into it.
- **B: one wizard per type, copied from Kafka.** Fast to start; the shell code
  repeats seven times and drifts, the same failure invariant #3 names for the
  assistant tools.
- **C: a guided mode inside the editor.** No new route, but it grows the
  2,200-line editor further and mixes two ways of filling one form.

### Entry point

- **Type picker on "+ New connection" (chosen).** One button; every type is
  visible with what its setup does.
- **One header button per type.** Seven buttons in the header.

### Backend depth

- **Today's test plus three small read-only checks (chosen).** Claim check,
  payShield NC detail, NATS subject rule. Sizes S.
- **Discovery endpoints** (gRPC methods, DB tables, read-only proof). Larger;
  only useful once gRPC / DB wizards exist, which David excluded.

## Trade-off analysis

The shell costs a refactor of a working Kafka wizard now, against a copy per
type later. The claim check mirrors the planner's rules instead of calling the
planner: the planner works on a whole network plan fetched from the
scenario-service, and the wizard has one draft connection. The rule text is
small and both copies are tested; if they ever disagree, the planner's 409 is
still the bouncer at start time (invariant #6: the registry is the bouncer,
the wizard advises).

## Consequences

**Easier:** a new ISO 8583, payShield or NATS connection is set up in order,
proven on the wire before it is saved, and a listener's port or subject
conflict shows before the first network start.

**Harder:** two copies of the subject rule (planner and claim check); framing
presets now have three mirrors (`payprobe_common.link_framing`, the editor's
model list, the wizard's preset cards with explicit keys). A preset change
touches all three; `wizard/iso8583-wizard.model.spec.ts` pins the wizard's copy.

**Revisit:** if REST, gRPC or DB probe become confusing, they get a wizard in
the same shell; gRPC and DB then need the discovery endpoints from the
rejected option.

Choices made for David, each changeable: outbound TCP and payShield may save
untested, NATS and Kafka may not (a broker is reachable or the connection is
useless); an inbound claim check that fails may be overridden with an explicit
"save anyway" (the port may be freed first, or overridden per environment),
and a local holder is only a warning while fleet hosting is live; the claim
check looks at running pieces only, not at saved
simulators that are stopped; preset detection proposes, never auto-selects
when more than one preset fits.

**Out of scope here:** wizards for REST, gRPC and DB probe (David, 2026-12-03);
discovery endpoints; a stored "untested" mark; header-echo TCP connections
(the payShield wizard covers the HSM case); editing an existing connection in
a wizard.

## Action items

Gate: orchestrator and worker suites per package with `PYTHONPATH=packages`
from `packages/`; `npm run build` in `packages/portal` with no new warnings;
pure model specs through a local runner (the portal has no test runner).

**Phase 1. Backend checks**
1. [x] `POST /connections/claim-check` (decision 6) with tests: port held by a participant, by a simulator, by another process, free; NATS subject conflict, warning, queue-group fan-out; non-inbound refused with a clear message.
2. [x] payShield health check records NC detail; `/connections/test` returns `health` and `detail` (decision 7), with a test against the payShield simulator.

**Phase 2. Shell and picker**
3. [x] `connections/wizard/`: shell, problems, shared styles and helpers.
4. [x] Kafka wizard moved into the shell, route `/connections/new/kafka`, old route redirects; model unchanged, its spec still passes.
5. [x] Type picker on "+ New connection"; "Kafka wizard" header button removed; Kafka page link updated.

**Phase 3. Wizards**
6. [x] ISO 8583 over TCP: who connects, address, message format (dialect, preset cards, paste-a-frame detection, fine-tune framing, correlation), session + health, prove it (test with wire journal and step hints / claim check), review.
7. [x] payShield: name, address + header, prove it (NC detail), review.
8. [x] NATS: direction + name, servers + auth (test), subjects + queue group + codec (claim check for inbound), review.
9. [x] Model specs: step gates, mapping onto `Connection`, preset detection, failure-to-step mapping.

**Phase 4. Docs and verification**
10. [x] `docs/adapters/connection-wizards.md`; `docs/adapters/kafka.md` route; README docs table; CLAUDE.md ADR list; ATLAS; operate skill.
11. [x] In-app: every step explains itself; the docs page how-to card points at the picker.
12. [x] `npm run build`, `format:check`; orchestrator and worker suites.
13. [x] Memory note.
14. [ ] Host click-through of the picker and the four wizards (owed to David).
