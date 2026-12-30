# PayProbe Atlas — the architecture, with its reasoning

This is the handover document: not what the code does (the code says that),
but what we **decided and learned** building it — why the system has the shape
it has, which alternatives were rejected and why, and what should happen next.
Written 2026-07-07 as a knowledge transfer from the AI collaboration that
built most of the platform between 2026-06-19 and 2026-07-06. Companion to
[`CLAUDE.md`](../CLAUDE.md) (the short rulebook).

---

## 1. The thesis

PayProbe started as a scenario tester (send ISO 8583, assert on the response)
and grew, decision by decision, into something more specific and more
valuable: a **digital twin of a payment network**. The end state it is
converging on: model your acquirers, switches, issuers, HSMs and gateways as a
wired network; drive realistic traffic mixes at production rates; inject
faults; and walk away with an evidence-grade verdict — a resilience
certificate, a compliance percentage, a signed Go/No-Go.

That thesis explains most architectural choices below. When in doubt about a
feature's design, ask: _does this make the simulated network more faithful,
or the verdict more trustworthy?_ Features that do neither have historically
been cut (see §10).

## 2. The three graph levels (ADR-0004)

One `Step`/`Edge` substrate, three artifact types, three meanings:

| Level | Artifact             | Runs how                                  | Edge means                  | Verdict                   |
| ----- | -------------------- | ----------------------------------------- | --------------------------- | ------------------------- |
| 1     | **Scenario**         | run-to-completion in the worker           | "then" (control flow)       | pass/fail + assertions    |
| 2     | **Participant flow** | long-lived listener (trigger→logic→reply) | "then"                      | none — it _serves_        |
| 3     | **Network**          | started/stopped as a unit                 | "sends traffic to" (wiring) | health (live/total/ready) |

The deliberate part: **these are three document types, not one**. A full merge
("Option C", one `Flow` doc with a discriminator) was analysed and rejected in
ADR-0004 — run-to-completion and serve-forever are legitimately different
lifecycles; assertions and verdicts are meaningless for listeners. The
expensive unification (node schema, `GraphExecutor`, the visual editor) was
already shared; merging the documents would have bought churn, not capability.
Option C remains open for re-evaluation _only if_ the three stores/APIs start
duplicating logic — so far they don't.

Networks absorbed the older flat "Topology" (a manual callee-first list).
Wiring edges replaced manual ordering: start order is a topological sort,
`A → group → B` collapses to "A depends on B", cycles degrade to a warning
with list-order fallback. Migration reused topology ids so `requires_topology`
gates and bookmarks survived; the `/topologies` API and page were then removed
entirely — the run API (`/topology-runs`) intentionally survives under its old
name because it _is_ the run machinery networks execute through.

Node kinds on the network canvas and their contracts: `participant`
(flow_id × instances, optional base port), `scenario` (traffic initiator,
autostart, fired last, cancelled on stop, never an edge target), `simulator`
(saved simulator, started first, target-only), `group` (passive wiring target
that may fan out to participants — the only target-ish kind allowed outgoing
edges, because a fleet really does forward traffic).

**Auto-wiring** exists because the wiring is derivable: each flow's outbound
nodes name connections/groups, and connections carry ports —
`/network-flows/infer-wiring` resolves them against the other nodes' listener
ports. The Wire tool is an override, not a requirement. This was the single
biggest UX lesson of the project: _don't ask the user for what the system
already knows._

## 3. Execution homes

Three places code executes, and the boundary is principled:

- **Worker** (`packages/worker`): the engine. Scenarios (`GraphExecutor` →
  `ScenarioRunner`), participant flows (`FlowRunner` subclasses the same
  executor), all adapters and simulators, load drivers. The worker is
  deliberately _dumb about config_ — the orchestrator resolves everything
  (connections, groups, environments) and hands it finished payloads.
- **Orchestrator**: lifecycle and truth about runtime. Owns runs, listeners
  (`PARTICIPANTS`), simulators (`SIMULATORS`), network runs (`TOPOLOGY_RUNS`),
  load coordination, reports, diagnostics. All resolution logic
  (`_attach_connections/_groups/_step_environments/_fleet_endpoints`,
  `_prepare_flow_launch`) lives here so both the in-process and fleet paths
  share it.
- **Fleet** (ADR-0001, fully implemented): `worker.load_worker` generates
  load; `worker.flow_host` hosts listeners. Both coordinate through one
  bus (`InMemoryLoadBus` / `RedisLoadBus`) with the same patterns:
  heartbeat presence with TTL, claim-from-queue, advertise-into-registry.
  Fleet listener placement runs in callee-first **waves** so each wave's
  advertised endpoints re-point the next wave's outbound configs — that's
  what makes a switch on host B reach issuers on host A. Worker death is
  handled by re-placement with a cooldown; a re-placed placement is skipped
  by hosts if the instance is already advertised "up" (no duplicates from
  slow-but-alive hosts). Fleet mode is opt-in (`NETWORK_FLEET=1` + live
  hosts) precisely so dev/CI keep the zero-dependency in-process path.

Why the bus and not k8s per flow: analysed in ADR-0001 — k8s buys scale but
fights the ephemeral "spin up a network for one test run" workflow, couples
the product to a platform, and _still_ needs the endpoint registry. The
registry was the real work; it is reusable regardless of substrate.

## 4. The connection model — a hard-won story

This area burned the most iterations; the current model is the third design.

- A connection is **the shape** (adapter, protocol, framing); the
  **per-environment override matrix** is the single source of _values_
  (host/port per env). An earlier per-step connection×environment matrix and
  a per-step environment-override UI were built and then removed as
  misaligned.
- **Single `port`, both directions.** `listen_port` existed, caused split-
  brain bugs, and was folded into `port` (legacy docs self-heal on read).
  Direction lives on `mode: inbound|outbound`.
- **Connection-level `endpoints[]` multiplicity was built and then deleted.**
  It overlapped confusingly with participant groups. The rule that survived:
  _multiplicity is a group concern._ Groups are typed to one adapter family
  (validated + stamped), carry the selection policy (round_robin / weighted /
  failover / sticky-by-field), and are inlined into worker configs at
  launch. `selection.py` survives as the shared selector.
- Relay/proxy nodes are **dual-mode**: a terminal relay = transparent
  `TcpProxy` (byte-exact tap, decode or raw); a relay with a successor runs
  in-graph and exposes `${relay_id.response}`. This distinction fixed real
  bugs ("run HSM load through the network").
- payShield connections are `header_echo` on the wire — listeners and proxies
  force that protocol or they mis-decode host commands.
- **A connection names the system it reaches: one optional field, `service`**
  (ADR-0022). The service record (`services.json`) says who the system is:
  owner, tier, lifecycle, what it depends on. It holds no address and no
  secret, so the connection stays the only home of both. Which connections a
  service has and which scenarios cover it are derived on read, never stored.
  A list of connections on the service was rejected: two homes for one fact
  is the mistake this section already paid for.
- **How a step reaches a connection is written once**, in
  `payprobe_common/connection_resolution.py`: a picked connection, a picked
  group, or the default of the adapter type. The orchestrator's
  `_attach_connections` and the registry's coverage index both call it, and
  `orchestrator/tests/test_service_registry_wiring.py` holds them equal. A
  second copy of the rule would let the Services page promise a coverage the
  run does not deliver.
- **The index forecasts, the run records.** A run is stamped with the
  services it reached, read from the wired run and not from the index, so
  the record holds for the flags and the inline adapters of that run. The
  stamp is a column of its own (`runs.services`) and not part of the
  summary: a sign-off hashes the summary, and a registry change must not
  move a hash. Since phase 5 a sign-off's provenance lists the services
  and their builds, read from that stamp only; the stamp is frozen when
  the run starts, so the rule still holds. The status board (`service_status`, one row per service and
  environment) is a projection of finished runs: it keeps the run that
  finished last and nothing edits it. A run wires the steps of a `call`
  sub-scenario to the connection they pick only with
  `PAYPROBE_WIRE_SUB_SCENARIOS=1` (ADR-0022 item 23, built 2026-12-30). The
  default is off because the setting moves where existing sub-scenario
  steps dial, so until an installation sets it the index's `via call`
  promises more than a run delivers. Which documents a run build wires is
  answered once, by `_wired_documents`: the wiring passes and the load
  refusals read it, and it gives a shared sub-scenario document once,
  because a step wired twice is read as a step of another type.
- **A service is a collection, and a request is a scenario with one step.**
  The owner's model is a Postman collection: the calls of a service, each
  one sendable. A request record of its own was rejected: it would be a
  second home for a step, with its own validation, versions, export and
  journal. A one-step scenario already is one call, so the index only marks
  it. **Send has one executor and one build**: `POST /playground/send-step`
  builds the step with the run's build and runs it in the run's step
  runner, so Send shows what a run would do with the step. It keeps no run
  record and files no board row: one request must not replace the verdict
  of a full run. A third way to execute a step with rules of its own
  (`/playground/execute` takes no assertions and no `${...}`,
  `/nodes/execute` wires no connection) would have drifted from the run.
- **A contract is a reference, the connection is what is sent.** An uploaded
  OpenAPI file (ADR-0022 phase 4) is parsed into operations and kept in
  `contracts.json`, keyed by connection. It is compared with the
  connection's `actions`; a run and Send never read it, so deleting it
  breaks nothing. Executing a contract at run time was rejected: it would
  be a second home for what an `http` step sends, and the worker would need
  the document. Adding an operation therefore writes the named action on
  the connection and saves the request as a one-step scenario. **What an
  `http` action sends is written once**, in
  `payprobe_common/http_actions.py`: the adapter builds the request with it
  and the coverage view matches a step to an operation with it. The upload
  is a file body, bounded at 2 MiB and 2,000 operations, read with the safe
  YAML loader, local `$ref` only: the registry opens no outbound connection
  for a contract.
- **A build is declared, frozen at run start, and never read again.** The
  version of a service deployed in an environment (ADR-0022 phase 5) is a
  key of the service record that only the build routes write; a save of
  the record keeps it. The orchestrator reads it once when a run starts
  and writes it into the stamp. The board and the sign-off read the stamp,
  never the registry: a build declared after the run started cannot change
  what a verdict or a signed record says it judged. Asking the system for
  its version was rejected for now: every protocol would need its own
  probe, and the declared value is what a release process already has.
  The price is stated on the page: "declared by", never "verified". No
  model tool declares a build, because the value enters a signed hash.
- **Impact is the dependency graph read backwards.** "This service
  changed, what do I run" follows `depends_on` over "used by", breadth
  first with a visited set and a depth of 5. A run with dependents is the
  run by service with one flag; the orchestrator reads the set from the
  registry and never falls back to the service alone.
- **Creating a service is a wizard, editing it is a form.** The owner asked
  for the wizard. It reuses the shell of the connection wizards (ADR-0017)
  and writes nothing before its last step. The registry has no transaction
  across a service, its connections and its builds, so the last step lists
  each write with its result and retries what failed instead of rolling
  back.
- **A file registers many services, and it carries records only.**
  `POST /services/import` (ADR-0022 phase 6) reads the body of
  `POST /services` many times over, checked by the same model, and writes
  the batch in one save or not at all. It is a dry run unless `apply` is
  true, as the migration routes are: one call can write 500 records.
  Membership and builds stay out of the file. Membership is a field on the
  connection, a second store, and a file that wrote both could stop half
  way. A build is a fact of one environment of one installation. A replace
  is the save of the record, through one function, so it keeps the builds
  the same way. The export lives at `/export/services`, outside
  `/services/`, because every one-segment name there is a service's and
  `export` is a legal name. No model tool imports: the write has no
  journal entry.

## 5. Simulators, chaos, and the verdict machinery

Simulators are worker classes registered in one from-config registry:
rules-driven `TcpResponder` (universal ISO 8583 / header-echo),
`PayShieldSimulator` (NC/A0/BU/CW/CY/CA/EC/M6/M8 with real crypto under a test
LMK), `VisaSimulator` (functional Base I: auth/reversal/network-mgmt/clearing

- opt-in CVV2/PVV/ARQC), `HttpResponder` → `CyberSourceSimulator` (REST
  decision ladder). "Spec-exact" VISA is explicitly Phase 2 — functional
  coverage first was a scoping decision, not an oversight.

On top: the **chaos dial** (live fault injection per simulator: latency,
drops, malformed frames) and timed **storms** (outage/brownout/flapping);
then **resilience certification** — a storm + load-run observed and scored
(availability, absorption, recovery, latency bands → gates → grade) into a
certificate at `/resilience`. Separately, functional runs feed **two-mode
reports** (improvement vs Go/No-Go) with explicit gates, provenance (what ran
against what — runtime-resolved endpoints are recorded for this), and an
immutable, tamper-evident sign-off snapshot (ADR-0003). MCP `certify_run`
exposes it. Approving a sign-off is a human act: a user with `admin` or
`operator`, never a service token, an agent or an MCP tool (ADR-0021
phase 0).

The **trace** system stitches one transaction across every hop by correlation
id (DE 11 by default): per-listener ring buffers, `/participants/traces`
index, wire-level + engine-log per step with a timing waterfall on run
reports. Fleet hosts ship _new_ hops to a per-run bus stream with their
heartbeat (ts-watermarked), and the orchestrator merges them — so the Network
Trace page is fleet-transparent. Capture is off by default; the global toggle
propagates to fleet hosts over the bus.

## 6. The assistant

Two assistants, deliberately distinct: the scenario editor's one-shot
"✨ Ask AI" (NL → flow/scenario draft, catalog-grounded), and the **general
config assistant** — a multi-turn tool-calling agent (portal slide-over,
streaming SSE, sessions).

Its architecture is the repo's best pattern and worth copying:

- **One toolkit** (`payprobe_common/agent_toolkit.py`): 49 tools (35 read / 11 write / 3 execute, counted 2026-12-27) declared
  once — name, read/write tier, JSON schema, handler — against a `Backend`
  protocol of primitive resource ops. Two backends: stores (in-process in
  scenario-service) and REST (standalone `payprobe-assistant`). Both
  pre-unification test suites pass unchanged against the shared core; that
  parity proof is the standard for future refactors here.
- **Reversibility as the safety model.** The user chose autonomous writes
  with no per-change confirmation; the counterweight is the serializable
  change journal — every write records `before`, restore is pure data,
  sessions persist in Redis, and Undo rolls the whole session back newest-
  first. Advisor mode = read tier only.
- **Guardrails in the dispatch layer**, never the prompt.
- **Runtime visibility is read-only**: platform status, runs, network runs,
  listeners, simulators, load history. The assistant configures; the operator
  runs. That line is intentional — don't give the model start/stop.

Known assistant history worth remembering: tools missing a domain cause the
model to _misuse the nearest tool and confidently report nonsense_ (happened
with environments, then networks, then runtime state). The fix is always a
real tool with a description that disambiguates, added once in the toolkit.

**2026-09-23, the pattern generalised: agent-hub (ADR-0010, `packages/agent-hub`,
:8600).** The config assistant became one of several *agent principals*:
versioned, immutable-once-published definitions (role, instructions, tool
allowlist from the same toolkit, mode `advisor | plan | full`, write scope,
per-heartbeat limits, daily budget, triggers, RBAC) run as bounded
*heartbeats* that end in a durable record, composed into JSON-DAG
*workflows* with human approval nodes. Six builtins (`config`,
`scenario-author`, `observer`, `certification-planner`, `reviewer`,
`failure-triage`, plus `plan-executor` as the only `full`-mode one, reachable
only behind an approval) and two reference workflows. The assistant
(`packages/payprobe-assistant`) is mounted inside agent-hub at `/assistant`;
the standalone :8400 container was removed 2026-09-23, so `/api/assistant/`
is agent-hub's. What carried over unchanged: one toolkit,
guardrails in dispatch not prompts, reversibility from data. What was added:
the untrusted-data envelope on runtime reads, an LLM egress allowlist, and
the rule that no agent side effect happens without a journal and a gate
(CLAUDE.md invariants 9 and 10). Operate it with the `payprobe-agents` skill.

**2026-12-24, workflows start runs (ADR-0020).** The line above still holds
for the model: it cannot start a scenario run, cancel a run or start or stop a
network (its one start is the older `start_load_run` tool, `full` mode only
and capped at `AGENT_LOAD_APPROVAL_TPS`). What changed is the *workflow*: a
`run` node
starts a scenario run or a load run, waits for it and hands the verdict to the
next nodes as data (`passed`, `status`, `run_id`, a headline `summary`). The
engine executes it, not a model: `start_run` is not in the toolkit registry,
so no allowlist, chat loop or plan can name it (the tripwire is
`test_no_model_can_name_a_scenario_run_start`). A `run` node is always below
an approved human gate, with no `mock` exemption; the request is rendered
when the gate is requested, shown in the inbox, and sent unchanged. It names
registry content by id and one environment by name; inline environments,
scenarios and data rows are refused. The engine stops only the platform runs
it started. Workflows also gained their own `triggers` (event, schedule): a
triggered run has no roles until a human approves a gate in it, then acts as
that approver. A toolkit tier for run starts was rejected because the registry
feeds three model loops; an ungated start on a named environment was rejected
because the orchestrator's `/schedules` already does unattended runs with a
human-configured target. Nightly regression is therefore: a schedule starts
the run, its `run.failed` event triggers the workflow that triages it, and a
rerun waits at a gate.

## 7. Security model

Fail-closed JWT gate on every service (`PAYPROBE_ENV=dev|test` opens it for
local work); auth-service issues user tokens, services mint short-lived
HS256 service JWTs from the shared `AUTH_JWT_SECRET` (MCP server, assistant,
scenario-service→orchestrator bridge all use the same scheme). RBAC in the
portal (admin-only pages, nav filtering, last-admin lockout guard). Secrets:
`SecretBox` (`payprobe_common.crypto`, one implementation — the historical
scenario-service mirror is now a re-export shim; `enc:v1:` format) encrypts
secret-named fields at rest;
the Secrets vault page inventories without revealing; code-node execution is
sandboxed in a netns.

**Closed 2026-07-07:** the standalone assistant now runs the same fail-closed
caller gate as every other service (`assistant_service/auth.py`); it only ever
lacked it historically — do not remove it when touching main.py.

**Agents (2026-09-23, ADR-0010; reviewed 2026-09-24):** a heartbeat acts
under an on-behalf-of JWT for the invoking user (`act` claim, never `svc`);
agent-hub's own door refuses any token carrying `act`. Event-, schedule- and
webhook-woken agents act under a roleless principal, and since the review
that principal can never execute a `full` heartbeat: no platform service
checks roles on writes (the "downstream RBAC" the first design cited does
not exist), so the fence is agent-hub's own. `full` needs a human caller or
an approved gate on every executed path, a `full` agent cannot carry an
unattended trigger, and an `rbac.edit` holder cannot publish a wider grant.
The MCP server's minted JWT carries `svc`, which only agent-hub's gate reads:
a service may wake and run, never decide an approval, revert or pause. Two
fences exist nowhere else: the LLM egress allowlist (`agent_hub/egress.py`: a
prompt may only leave for the official provider hosts, the operator's
`ASSIST_LLM_BASE_URL` host, or `AGENT_HUB_EGRESS_ALLOW`; redirects refused),
and inbound webhooks credentialed by an HMAC over the body instead of a
bearer. Secret-named values are masked in every tool result and every
heartbeat record an API caller sees; the journal is SecretBox-encrypted at
rest. The injection pack (`agent-hub/tests/test_hub_injection.py`) and the
gate pack (`test_hub_gates.py`, `test_hub_auth_hardening.py`) are the
security case; the review itself is
`docs/history/2026-09-24-adr-0010-security-review.md`.

**Workflow run nodes and triggers (2026-12-24, ADR-0020):** a `run` node's
platform call carries an on-behalf-of token whose `sub` and `roles` are the
invoking user's, or, when an event or a schedule started the workflow, those
of the human who approved the nearest gate on the executed path (`decide`
records the approver's roles). The same rule now covers `tool` nodes and gated
agent tasks. The orchestrator checks no roles (assessment item 9), so today
this is attribution, and the fence is agent-hub's own: the gate, the frozen
request, the by-reference request contract. Known gaps, written down in the
ADR: a start is not idempotent across an engine crash (a node found `starting`
after a restart is failed, never replayed, and the operator checks the run
list); the trigger fences use an in-process lock, so a second agent-hub
replica needs a database lock first.

**The `mock` label stopped being a gate exemption for tool nodes
(2026-12-25).** ADR-0010 D3 let a write or execute `tool` node skip the
approval when it was labelled `environment: mock`. Nothing proved the label
from the call: registry writes take no environment at all, so the label
published an ungated `upsert_connection`. A write or execute `tool` node now
always needs a gate, at publish and in the engine; the label only narrows the
write scope. The write scope itself refuses an inline environment document
and a `start_load_run` without an in-scope `environment_name` (the one key
its handler sends) when the scope lists environments by name. Not closed, on the assessment list: `playground_execute`
cannot be held to an environment (a `raw` target is a host and a port), and a
`full` agent task labelled `mock` is still ungated for registry writes.
Publishing also reads condition expressions now (`exprs.check`), so
`node.field` without `${}` is refused when published, not when it runs.

**The security test module, safety layer (2026-12-26, ADR-0021 phase 1).**
The module lets an organisation attack its own test systems. Phase 1 builds
only what makes that safe, and no attack. It is optional
(`PAYPROBE_SECURITY_MODULE`, default off: the routes answer 404 and the portal
shows no Security group). Why each fence has its shape:

- *The fence is where the socket opens, not where the run starts.* A check at
  the start cannot see a DNS change, a redirect or a template that builds
  another URL. So the orchestrator signs a scope (targets with their frozen
  addresses, limits, test card ranges, the run id), `AdapterRegistry`
  verifies it, and every dial site calls `guard_connect`. A source-walking
  test fails when a dial has no guard, which is what keeps the next adapter
  honest. A second signal, a marker on the task tree, refuses a socket that
  code without a scope tries to open inside a security run.
- *The class is not the fence.* `test` is a necessary condition. The fence is
  the exact host list on a record that a second person approved. Production
  has no override, because an override is the first thing an incident uses.
- *The class lives in the audit chain, not in the registry.* The decision put
  it on the environment document in scenario-service. Built that way, the
  class and its audit row would be two writes in two services. Instead the
  class is the last `class_changed` row, bound to a store-managed
  `registry_uid`, so it cannot change without its row and does not survive
  delete-and-recreate. The stop latch works the same way.
- *Roles mean something only where identities do.* The orchestrator checks
  roles here for the first time on a write path, and requires a person.
  Where a token can be minted by anyone who read the repository (dev claims,
  a dev `PAYPROBE_ENV`, the placeholder secret) the module accepts loopback
  targets only and marks its audit rows `dev`.
- *Removed, not starred.* The one redactor now replaces PIN, PIN block, CVV,
  track data, payment keys and HSM command data with `[removed:<kind>]`. A
  star mask keeps the length, and for a PIN block the length is information.
- *Fleet later.* Load workers and flow hosts refuse a scope. Carrying it there
  belongs to the phase that needs volume.

Known limits are in `SECURITY.md`. The module's own screens are the Security
group (`portal/src/app/security/`): Overview, Authorisations, Audit.

## 8. The portal

Angular 22 (upgraded from 20 on 2026-07-18), standalone components, signals, OnPush; the `pp-*` design system
(tokens, shared/ui) with a two-level sidenav. Conventions that matter: pages
own a `*.service.ts` with signal state; file-backed manage pages follow the
two-pane list+editor pattern; the network canvas and the scenario constructor
are **separate components on one Step/Edge model** — a deliberate choice
(threading a third mode through the 3k-line constructor risked the two
existing modes; the canvas's needs diverged anyway). Three topology-map pages
exist (map 1 controllable, map 2 big live diagram, map 3 "Chronoscope"
time-travel replay); map 2's containers and map 1's cards deep-link to the
canvas. Retiring map 1/2 in favour of canvas overlays is a queued idea, not
done.

The portal cannot be built in AI sandboxes (node_modules symlink issue) —
every portal change in this collaboration carried a "needs local
`npm run build`" caveat, and that debt exists **right now** for the canvas,
assistant panel and map changes.

## 9. Test culture

~1,275 Python tests across six suites, all offline (fakes for providers,
`InMemoryLoadBus` for fleet behaviour, `fakeredis` for the Redis
serialization paths, `FakeBackend` for the assistant's REST surface).
Patterns: real in-memory stores over mocks; scripted LLM callers; regression
tests are written from user-visible symptoms (e.g. "running 0/0 but 2 sims
up" became `test_simulator_only_network_health`). Environmental failure modes
and collection rules are in CLAUDE.md — trust them before debugging "broken"
crypto tests. CI (.github/workflows/ci.yml) runs every suite — worker, report-service, orchestrator, scenario-service, mcp-server, payprobe-assistant, the showcase guard test — plus portal build, Playwright golden-path smoke, and a docker-compose mock-integration run; `payprobe_common` is installed editable where imported.

## 10. Things we built and removed (so you don't rebuild them)

- Connection `endpoints[]` + routing adapter (overlapped groups).
- Per-step environment-override UI (matrix replaced it).
- The `/topologies` CRUD API, Topologies page, and MCP topology tools
  (absorbed by networks; run API kept).
- A connection×environment matrix at the step level (misaligned abstraction).
- `TestPay` sample adapter → renamed RestPay → folded into the generic `http`
  adapter (aliases removed).

The pattern: overlapping abstractions get cut in favour of the one with the
clearer owner. When two features answer the same question, one of them is
debt.

## 11. Roadmap — with the why

**Now (hygiene):**

1. Commit the current uncommitted batch; rebuild the two service images
   (their Docker build contexts changed with the toolkit unification).
2. `npm run build` the portal + click through canvas/assistant/maps — the
   accumulated unverified-UI debt.
3. Real-Redis fleet smoke: two `flow_host`s, `NETWORK_FLEET=1`, kill one
   host mid-run, watch re-placement + fleet trace stitching.

**Next (safety + polish):** 4. ~~Assistant caller-JWT gate~~ — DONE 2026-07-07 (same fail-closed gate as
the other services; `PAYPROBE_ENV=dev` opens it locally). 5. Standalone-assistant cutover — **flip DONE 2026-07-07**: portal
`assistantApiBase` now defaults to the standalone (dev `:8400`, prod
`/api/assistant`); a Settings → Endpoints override can still point back at
the shim during transition. (Superseded 2026-09-23: the standalone container
is gone, the same app is mounted inside agent-hub, dev `:8600/assistant`,
prod `/api/assistant` unchanged; see §6.) Provider config (revised 2026-07-13): the
standalone is still the LLM egress boundary — only it calls providers —
but the key is managed in ONE place again: `ASSIST_LLM_*` env wins when
set (prod override); otherwise the service pulls the Settings →
AI assistant config from scenario-service over the service-gated
`GET /assist/config/material` (service JWT with `svc` claim, 403 for user
tokens — the same pattern as `/test-data/keys/{name}/material`, so
user-facing reads stay masked), cached ~15 s so Settings edits apply
without a restart. `ASSIST_SETTINGS_LLM=0` disables the fallback. **Shim retirement RE-SCOPED 2026-07-07 (same
lesson as §12 — check what a deletion actually costs before doing it):**
the routes stay as a _deprecated, test-anchored shim_. Deleting them
looked like ~150 lines of cleanup; pulling the thread showed the three
agent suites drive the StoresBackend + the sync→async scenario-store
bridge + session persistence through those routes — the in-process half
of the two-backend parity architecture §6 values. The tool layer is
already unified, so the drift risk the retirement was meant to kill is
gone; the routes are thin dispatch. Delete them only if the StoresBackend
path is itself ever dropped. Don't add features there (note is on the
routes); the standalone is the live surface and carries its own
endpoint-level suite (chat/revert/SSE/auth). 6. ~~Unify `crypto.py`~~ — DONE 2026-07-07 (scenario-service re-exports
`payprobe_common.crypto`). 7. Small paydowns: txn-type → starter-flow dropdown in the test console;
~~Grafana worker-RSS trend panel~~ — already existed (verified
2026-07-07: worker `read_rss_bytes` → heartbeat `rss_bytes` →
`payprobe_load_worker_rss_bytes{run_id,worker_id}` in load_coordinator →
two panels in `payprobe-load.json`, "Soak — worker RSS" + `deriv()` leak
rate; this list was stale); ~~crypto-key-by-name~~ — DONE 2026-07-07:
`${key.NAME}` anywhere in a scenario resolves to registry key material at
run build (orchestrator `_attach_test_data`, same best-effort pattern as
pools; unresolved tokens stay literal and fail loudly at the crypto step).
Material transits only the service-gated
`/test-data/keys/{name}/material` (403 for user JWTs — the vault's "reads
mask" holds for people; static bearer / `svc` JWT / open dev pass);
~~`/peers` outbound leg~~ — DONE 2026-07-07 for the in-process engine:
`worker/adapters/socket_registry.py` (register on connect / unregister on
drop+close, wired into TcpAdapter `_open`/`_on_disconnect`/`disconnect`),
merged into /peers `outbound` as `source: "engine"`. Sockets inside
separate load-worker processes are deliberately NOT reported — a
fleet-scale socket inventory (up to 100K conns) is a different problem.

**Then (product):** 8. ~~Showcase network~~ — DONE 2026-07-07: `scripts/showcase.py`
(`make showcase`) builds+starts driver → switch → 3 issuers + payShield via
the public APIs; `docs/getting-started/showcase.md`. `--certify` drives a
load run + payShield chaos storm and scores a resilience certificate — the
full thesis (spin up, stress, verdict) in one command. 9. Proxy-tap stage 2 (intercept/stub/capture/TLS) — ADR-0002's deferred half;
unlocks testing _against_ real endpoints with selective stubbing. 10. Spec-exact VISA (Phase 2) and further schemes (Mastercard is the obvious
next), leaning on the pack/certification machinery. 11. **Consolidate the topology-map surfaces — see §12.**

Also (added 2026-07-21): **Payment-provider integration** (ADR-0009 — all five
phases landed 2026-07-20 → 07-21). PayProbe couldn't model a *merchant ↔ PSP*
network; now it can. Three planes, each on existing machinery, no per-provider
adapter class (the TestPay lesson, §10): **provider packs** over the generic
`http` adapter drive the data plane (one bounded code change — an
`oauth2_client_credentials` strategy + `form` bracket encoding in the shared
http runner; `external: true` connections are refused by the load engine so
nobody hammers a real sandbox); **provider simulators** (`StripeSimulator` /
`AdyenCheckoutSimulator` / `PayPalOrdersSimulator`, `HttpResponder` subclasses
per the CyberSource precedent, with documented test triggers and **webhook
emission** — a `WebhookEmitter` in the responder base that calls the merchant
back with provider-correct signatures, fire-and-forget, chaos on the emission
leg) hold the offline plane; and one generic **`mcp` client adapter**
(streamable HTTP + stdio, per-call sessions) is the control plane — MCP as
operations surface, explicitly rejected as payment transport. The three packs
proved the convention set (Stripe = form+bearer, Adyen = JSON+header, PayPal =
JSON+oauth2), so further providers (Square, Razorpay, Mollie, Paddle, …) are
config-only — [docs/authoring-a-provider-pack.md](authoring-a-provider-pack.md)
is the recipe. A `/diagnostics` **providers layer** answers "why doesn't my
provider connection work?" (credential-set → token-obtainable / reachable).
Assistant/MCP-server passthrough to provider MCPs was weighed and deferred
(invariant #3 — the existing `install_pack` / `diagnose_platform` /
`playground_*` tools already give an AI client the on-ramp; the `mcp` adapter
earns passthrough only once scenarios prove it). Owed: a host portal build
(PSP simulator presets, adapter-catalog `mcp` entry) + `make test`.

Also (added 2026-07-16): **Playground — ad-hoc execution by reference**
(ADR-0007) — backend landed (phases 1–3): `GET /playground/targets` (read-only
merge of connections × override-matrix environments, running simulators,
participants incl. port-less NATS subjects + fleet instances, groups, crypto
functions), `POST /playground/execute` (server-side target resolve so
connection secrets never round-trip — the one genuine architectural gap the
ADR identified; execution fully delegated to `WorkerEngine._execute_step` /
`run_crypto`, echoes masked with the CaptureBuffer redaction rules), per-user
in-memory history + re-fire + save-as-scenario (the promote-to-authored-test
on-ramp), `playground_hits` contamination counter on running simulators, and
the assistant/MCP pair `playground_targets`/`playground_execute` — the latter
introduced a third toolkit tier, **`execute`** (fires traffic; never
journalled — invariant #2 is about config writes; advisor never sees it, plan
mode is execution-refused). Samples (added 2026-07-16): `/playground/targets`
now carries `samples` — ready-made example interactions per element family
(`samples.wire[protocol-or-adapter]`: iso8583/visa/header_echo/payshield/
http/cybersource/nats/grpc) plus one runnable parameter set per crypto
operation (`samples.functions.crypto`, coverage + fires-green enforced by
tests); pure data in `orchestrator/api/playground_samples.py`, surfaced as
one-click chips in the portal composer. Still owed: a host `npm run build` + click-through of the portal
`/playground` page (page + sample chips written 2026-07-16, unverified —
sandboxes cannot build the portal); deferred by design: trace-hop origin tagging (needs in-band correlation) and folding
`/hsm/command` into the playground (deprecate-don't-break, MCP tools
reference it).

Also (added 2026-07-14): **NATS messaging support** — ADR-0006 landed all six
phases. NATS is now a first-class adapter family (`packages/worker/adapters/nats/`):
outbound `NatsAdapter` (publish / request / JetStream publish, json/bytes/iso8583
codecs), rules-driven `NatsResponder`, and `NatsFlowResponder` — talking to a real
external 3-node JetStream cluster in `infra/docker/docker-compose.yml` (the broker
is infrastructure like redis/postgres, chaos-tested from the outside, never
PayProbe-managed). The key architectural change: NATS participants are **port-less**
— the network-flow planner learned a second claim vocabulary, `(server, subject,
queue_group)`, alongside `(host, port)` (see invariant #4). JetStream stream/consumer
declaration is created-if-missing and ownership-tracked (teardown removes only its
own consumers). `nats-py` is an optional dep (absence skips, like aiohttp/grpcio).
Still owed: a host `npm run build` + click-through of the portal pieces (simulator
preset, adapter-catalog entry, typed connection editor — unverifiable in AI
sandboxes); deferred by design are TLS to the cluster (aligns with ADR-0002's TLS
deferral) and wildcard-subject overlap detection (`pay.>` vs `pay.auth.*` — phase 1
checks exact subject matches only).

Also (added 2026-12-02): **Kafka messaging support** (ADR-0015). The NATS pieces
were mirrored, not re-invented: codecs and the rule matcher moved to the shared
`packages/worker/adapters/messaging/`, and `packages/worker/adapters/kafka/`
holds `KafkaAdapter` (produce / request-reply on Spring Kafka headers /
consume-with-match), `KafkaResponder` and `KafkaFlowResponder`. The one
deliberate difference from NATS: **there is no Kafka broker in the stack**.
PayProbe is a client of the operator's cluster, so it never seeds, reconfigures
or deletes what it did not create (topics only with `create_topics`, deleted
only with `delete_on_stop`, 1 h retention by default). The planner's third
claim vocabulary is `(cluster, topic, group_id)`; a consumer group is the
Kafka equivalent of a NATS queue group, and two flows without explicit groups
on one topic are the 409. Request/reply costs one group-less reply consumer
per client instance that reads every reply (N workers x reply rate); that is
written into the ADR as the price of not needing reply partitions per worker.

Also (added 2026-12-03): **Avro on Kafka with the team's Schema Registry**
(ADR-0016). The codec lives in `packages/worker/adapters/messaging/avro.py`
(`fastavro` for the binary, `httpx` for the registry, both in the worker's
`kafka` extra). It is async and owned per adapter / responder instance, unlike
the other codecs, because a schema is fetched from the registry on first use;
after that no message costs a registry call. The registry is read only, the
same stance as the cluster: PayProbe never registers a schema and runs no
registry. Scenarios keep speaking JSON: decimals cross as strings so no value
is rounded, and decode then encode is byte-identical (checked against the
reference serializer on 2026-12-03). Two rules changed for every messaging
codec on the way: an unknown codec name is refused instead of falling through
to JSON, and ordering assertions compare numeric strings as numbers.

Also (added 2026-07-12): **insight-service follow-through** — the advisory ML
service (ADR-0005, `packages/insight-service`, :8500) shipped with its core
(failure categorization / explanation / outcome prediction, self-scoring
baselines) and platform wiring; portal surfacing, MCP tools ("Model insights
(advisory)" group), the shared `agent_toolkit` read tools (both backends),
and the in-service self-training loop (`INSIGHT_TRAIN_INTERVAL_SEC`, nightly
in compose) all landed the same day. Still owed: a host `npm run build` +
click-through of the portal pieces (unverifiable in AI sandboxes), and the
honest gate — if `error`/`unknown` stays under ~15% of failures the learned
layer never earns its keep and the heuristics win; that outcome is a
success, not a failure.

Also (added 2026-09-23): **agents (ADR-0010) follow-through.** Phases 1 to 4
are built and deployed in one day (registry, heartbeat runner, workflow
engine with approvals, events / schedules / MCP / inbound webhooks, alert
webhook, egress allowlist, injection pack, `agent-golden` CI step); the first
unattended scheduled `observer` wake against a real provider produced correct
findings. Still owed, in order: a PR to `main` so CI runs the agent-hub steps
at all (the branch alone triggers nothing), quotas beyond the per-agent daily
budget and David's defaults for `AGENT_LOAD_APPROVAL_TPS` / budgets,
insight-service as a first-class agent tool, retiring the `assistant` alias
container, the ADR status flip to Accepted after David's security review and
Go/No-Go (all done by 2026-09-24: the review found 17 real gaps, fixed on
the branch with tests, David reviewed it and gave the Go; the ADR is
Accepted). The honest gate here is the same as insight-service's: if the
agents' findings are not acted on within a few weeks of running, the schedule
is a cost with no reader and should be turned off, not defended.

Also (added 2026-12-24): **run nodes and workflow triggers (ADR-0020,
assessment items 61 and 62)** are merged to `main` (PR #24, 2026-12-25): 238
agent-hub tests at the merge, the real engine and REST backend run end to end
against the orchestrator's code in-process (scenario-service stubbed),
`ng build` clean.
Owed: a whole workflow with a `run` node against a running stack and the
portal click-through (runs view, approvals inbox, the Workflows tab guide).
The Agents page was reworked on 2026-12-25 so an operator reads state without
opening JSON: its own sidebar group with four deep-linked entries (Agents,
Workflows, Approvals, Activity; tab in the path, selection in `?sel=`), list
cards with mode, triggers, the last five outcomes and a waiting draft, an "At
a glance" view of a spec (a workflow as ordered steps, read-only: the canvas
of ADR-0010 D1 is still an open decision), and one page poll that feeds every
tab. Looked at in a headless browser against the real list shapes with made-up
activity rows; the click-through on a running stack is owed with the rest.
Deliberately not built: resilience runs and network start/stop as `run` kinds
(a network start needs a stop that honours stop-ownership), `certify` from a
workflow (sign-off stays a human act), `map` nodes, loops, per-subject queues
and finding dedup (items 63 to 67), per-workflow RBAC.

**Eventually (re-evaluate, don't assume):** 12. ADR-0004 Option C (single flow document) — only if the three stores start
duplicating logic. 13. k8s substrate for the fleet — only if bus+hosts hit real limits; the
endpoint registry carries over either way.

## 12. The topology-map surfaces (roadmap #11) — consolidation

There are **three "map" pages plus the canvas**, and the shared "Topology Map
1/2/3" naming made them _look_ like duplicates. They are not. **First-pass
lesson (2026-07-07): an attempt to merge Map 1 into Map 2 was reverted after
inspecting what each actually renders — they are different jobs.** Check the
rendered content, not the data source or the label, before merging anything
here.

**What exists today** (all under `packages/portal/src/app/topologies/`):

| Surface             | Route                                  | Nav label            | Job                                                                                                                                                          |
| ------------------- | -------------------------------------- | -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Map 1               | `/topology-map`                        | **Network Control**  | a **control board** — five sections (networks, routing groups, connections, standalone listeners, simulators) each with start/stop / enable-disable controls |
| Map 2               | `/network-map` (was `/topology-map-2`) | **Live Network Map** | the **live diagram** only — `/network-graph` nodes+edges, lane layout, animated data-exchange, activity feed. NO control sections.                           |
| Chronoscope (Map 3) | `/topology-map-3`                      | **Network Replay**   | **replay / offline review** — 8-min buffer, scrubber, chronicle, import/export                                                                               |
| Networks canvas     | `/network-flows`                       | (under Networks)     | **authoring** one network + its per-network live health overlay                                                                                              |

**Three distinct jobs — manage, watch, replay — plus per-network authoring.**
Map 1 (control) and Map 2 (diagram) share neither content nor purpose; Map 2
has none of Map 1's control sections, and those controls are only otherwise
reachable one-registry-at-a-time (Connections / Simulators / Groups /
Participants pages). Map 1's _combined_ board has real standalone value.

**The decision — clarity, not a merge:**

1. **Keep all three; rename for clarity.** DONE 2026-07-07: nav is
   "Network Control" / "Live Network Map" / "Network Replay" (not
   "Topology Map 1/2/3"); `/topology-map-2` redirects to the clearer
   `/network-map`. No component deleted, nothing lost.
2. **Keep Chronoscope separate** (a distinct mode); cross-link it from the
   live map ("replay the last 8 min").
3. **Keep the Networks canvas** — it is _per-network_ authoring; the maps are
   _global_ runtime (all running pieces incl. standalone). Different scopes.
4. **Cross-link the four** so they feel like views of one system — the
   map→canvas deep-links (already built) are the pattern to extend.
   DONE 2026-07-07 (items 2+4): a shared segmented switcher (Control /
   Live map / Replay, `topologies/map-switcher.component.ts`) sits in all
   three control bars, and the Live Network Map gained an additive node
   **action drawer** (`topologies/tm2-node-drawer.component.ts` — live stats,
   DE39/MTI breakdowns, deep links to simulator metrics & chaos, the flow
   editor, network trace, live sessions, diagnostics). The two maps also
   gained an honest **staleness state** (`shared/poll-health.ts`): failed
   polls flip Live → Stale with a banner + frozen animations instead of
   silently showing a dead board as live. All portal-only — needs a host
   `npm run build` to verify (§8).

**The trap (twice now):** don't merge by data-source or by the word "map".
Map 1 reads five services and renders controls; Map 2 reads one graph and
renders a picture; the canvas is scoped to one network; Chronoscope is offline
replay. Each earns its place. The only real cleanup was the _naming_, which is
done. Any deeper merge (e.g. adding a control affordance to the live diagram)
should be additive, not a deletion.

**Why the naming-only scope:** the deeper changes are ~2,400 lines of the most
animation- and drag-heavy portal code, portal-only, and the portal can't be
built in the AI sandbox (§8) — a blind merge here is high-regression. Anything
beyond naming wants a sighted
effort with `npm run build` in the loop, which is why it's a documented plan
rather than a rushed change.

## 13. Decision log pointers

ADRs: 0001 fleet (implemented), 0002 proxy tap (stages 1–2 built, TLS
deferred), 0003 report gates/provenance/sign-off (implemented), 0004 networks
unification (implemented, incl. alias removal), 0005 insight service (built,
advise-only), 0006 NATS (implemented), 0007 playground (backend + portal page
built; host-build verify owed), 0008 proxy-tap TLS (proposed — closes 0002's
deferred half), 0009 payment-provider integration (implemented, phases 0–5 —
Stripe/Adyen/PayPal simulators + packs + the generic `mcp` client adapter +
signed webhook emission + a diagnostics providers layer; portal presets owed a
host build), 0010 agent registry + orchestration (proposed; phases 1 to 4
built 2026-09-23 on branch `adr-0010`: registry, heartbeats, workflow engine
with approvals, wake sources, alert webhook, egress allowlist, injection pack;
phase 5 and the security review followed on 2026-09-24 and the ADR is
Accepted on David's Go/No-Go; handoff in
`docs/history/2026-09-23-agent-hub-handoff.md`), 0011 one ISO 8583 codec +
one field dictionary + binary wire encodings (Accepted 2026-09-24; phases 0 to 5
built the same day on `feature/adr-0011-iso8583-codec`, flag default on after a
real-environment run), 0013 ISO 8583 MAC on DE 64/128 + EMV DE 55 awareness +
simulator keys by `${key.NAME}` reference (Accepted 2026-09-25, phases 0 to 4
built the same day, opt-in by config; the first follow-on 0011 named;
closes standards-gap recommendation #1 — the worker, analyzer and catalog
codecs collapse into `payprobe_common/iso8583`, the bound format's
`encoding` reaches the socket, precedence flip flag-gated), 0012 database probe
adapter + run fixtures (Accepted 2026-09-25; phases 0 to 4 built the same day on
`feature/adr-0012-db-probe`, real-environment run done, `PAYPROBE_RUN_FIXTURES`
default on, portal click-through owed; the `db_probe_core` /
`db_probe_switch` keys that nine portal files, the catalog, the assistant, a
certification pack and the README already reference get a real worker class:
PostgreSQL + SQLite engines, read-only enforced by the database session,
named queries as connection data, opt-in writes with runner-executed
cleanup, run-level `before` / `after` fixtures flag-gated), 0014 loop node as a
canvas container with a per-step failure policy (`on_failure`: stop / next /
break / ignore, `error` ports, handled failures may pass; Accepted 2026-11-12), 0015 Kafka adapter family on the operator's existing cluster (Accepted
2026-12-02, phases 0 to 6 built 2026-12-02/03; no broker in the stack; Kafka
participants claim `(cluster, topic, group_id)`; guide in `docs/adapters/kafka.md`), 0016 Avro on Kafka with
the team's Schema Registry, read only (Accepted 2026-12-03, phases 0 to 5 built the same day; no registry in
the stack; section 2 of the Kafka guide), 0017 connection wizards in one shell
(Accepted 2026-12-03: a type picker on "+ New connection", guided ISO 8583 /
payShield / NATS / Kafka setup proven by a live check before saving the same
connection the editor saves, and a read-only claim check that mirrors the
network planner's port and subject rules for one draft; guide in
`docs/adapters/connection-wizards.md`), 0018 captured traffic as a runnable
regression baseline (Accepted 2026-12-12: the proxy capture and Playground
save-as-scenario pair each response with its own request per connection,
replace card data with the card pool's and STAN / RRN / times with per-run
generators, and turn the recorded response into field-level assertions, so
a new build's run names every field that changed; no new store, the existing
assertions, `regressions()` and gates carry it), 0019 secrets at rest required
outside dev (Accepted 2026-12-12: scenario-service, orchestrator and agent-hub
refuse to start without `PAYPROBE_SECRET_KEY` unless `PAYPROBE_ENV` is a dev
value; each file-backed store encrypts plaintext left from before the key on
its next load; secret-marked variables are encrypted, which they never were),
0020 run nodes and workflow triggers (Accepted 2026-12-24: a workflow `run`
node starts a scenario run or a load run below an approved gate, with the
request frozen at the gate and the verdict returned as data; the engine
executes it, no model can name it; workflows start on events and schedules
with four fences and hold no roles until a human approves), 0021 security
test module (Accepted 2026-12-26: an
authorisation record per target, a signed scope checked where the socket
opens, ten checks with a code verdict, findings with a retest and a security
gate. Phase 1, the safety layer, was built the same day behind
`PAYPROBE_SECURITY_MODULE` and holds no attack: see section 7. Its phase 0,
five platform fixes, was built the same day: the registry
answers connections, environments and NATS servers masked, a mask is a
reference by fingerprint that a save resolves only in a secret-named field,
and the runtime reads the clear documents from `/material/...`, refused to
user tokens and to the MCP server; traces and a simulator's recent requests
pass the one redactor `payprobe_common/redact.py`; the `matches` assertion
works; sign-off approval needs a user with `admin` or `operator`, and the MCP
approve tool is gone; sign-offs and schedules persist in the compose
files), 0022 service registry (Accepted 2026-12-27, phase 1 built the same
day: a thin `Service` record in scenario-service, membership as the one
field `service` on the connection, interfaces and covering scenarios derived
by the run's own step-resolution rule, a Services page with the assignment
panel; the registry is empty on a fresh installation; phase 2 built the same
day on `feat/adr-0022-phase-2`: the run stamp, run by service, the status
board per service and environment, read tools for models, the connection
delete guard on the index; revised the same day into a collection of
requests, a request being a scenario with one action step; phase 3 merged
2026-12-28 (PR #33): the request mark, the actions a connection offers,
Send of one step with the run's own build, the Requests section and the
request editor; phase 4 merged 2026-12-28 (PR #34): an OpenAPI 3 contract per `http` connection, its operations offered
as requests, operation coverage, the action keys `query` and `body_omit`;
the gRPC, ISO 8583 and Avro contract kinds are open; phase 5 merged
2026-12-28 (PR #35): a declared build per service
and environment, frozen into the run stamp and named by the sign-off, the
judged build on the status board, the impact view with "Run with
dependents", the New service wizard; phase 6 merged 2026-12-29
(PR #36): many services from one file with a dry
run (`POST /services/import`), the export of the registry as that file,
the import wizard; membership by file is open; item 23 merged 2026-12-30
(PR #37): a run wires the steps of `call`
sub-scenarios behind `PAYPROBE_WIRE_SUB_SCENARIOS`, off by default, the
default waits for the owner's run; item 24 built 2026-12-30 on
`fix/adr-0022-connection-delete-guard`: the MCP tool `delete_connection`
asks the usage of a connection first and refuses one in use, the Connections
page shows who uses a connection before a delete and a rename, and the
route itself asks nothing because the journal revert deletes through it). The finished build specs of the major
subsystems live in `docs/history/`, in the order they landed;
`docs/history/PROGRESS.md` and `docs/history/project-review.md` capture the
mid-project hardening pass. The
`.claude/skills/` operator trio (`payprobe-run-and-operate`,
`payprobe-config-and-flags`, `payprobe-agents`) is kept operationally accurate
and is the fastest answer to "which env flag / which endpoint / which agent".

---

_Written as a handover by the Claude collaboration that built this with
David. The single most transferable lesson from the whole project: the system
already knows most of what you're about to ask the user for — resolve it,
derive it, or advertise it before adding a knob._
