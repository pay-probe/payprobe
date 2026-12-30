# CLAUDE.md — read this first

Guidance for AI assistants (and new humans) working in this repo. This file is
deliberately short; the *reasoning* behind the architecture — why things are
shaped the way they are, what was decided and rejected, and the honest roadmap
— lives in **[docs/ATLAS.md](docs/ATLAS.md)**. Read that before proposing any
structural change; most "obvious improvements" here were considered and have a
recorded reason for not existing.

## What this is

PayProbe is a payment-systems testing platform: a visual scenario constructor,
protocol simulators (ISO 8583, payShield HSM, VISA Base I, CyberSource REST,
NATS and Kafka messaging, and the Stripe / Adyen / PayPal PSP simulators of ADR-0009),
canvas-authored **networks** of listening participants,
distributed load
generation, chaos/resilience certification, and Go/No-Go run sign-off. It is
becoming a *digital twin of a payment network*. Source-available under
PolyForm Noncommercial — it is positioned generically, not as any employer's
product.

## Monorepo map

| Package | Role | Port |
|---|---|---|
| `packages/scenario-service` | Config registry (scenarios, connections, formats, networks, services, …) + in-process assistant | 8000 |
| `packages/orchestrator` | Runtime: runs, listeners, networks, simulators, load, reports | 8100 |
| `packages/worker` | Execution engine + adapters + simulators; also `load_worker` / `flow_host` fleet roles | — |
| `packages/mcp-server` | FastMCP proxy over both services (HTTP + stdio) | 8200 |
| `packages/auth-service` | JWT auth + users/roles | 8300 |
| `packages/payprobe-assistant` | LLM-gateway assistant (REST-backed), a library mounted inside agent-hub at `/assistant` (ADR-0010 D2); the standalone :8400 container was removed 2026-09-23, nginx `/api/assistant/` → agent-hub | (8600) |
| `packages/insight-service` | Advisory ML insights: failure categorization + explanation + outcome prediction (ADR-0005; read-only, advise-only) | 8500 |
| `packages/agent-hub` | Agents (ADR-0010): registry of versioned agent principals and JSON-DAG workflows, heartbeat runner with journal/revert, workflow engine with human approvals, wake sources (portal, MCP, schedule, orchestrator events, signed inbound webhooks), alert webhook, LLM egress allowlist, hub-wide quotas, deterministic post-checks (regression vs run history), insight/run-history tools, workflow `run` nodes (scenario run / load run below an approved gate, executed by the engine, never a toolkit tool) and workflow triggers (event, schedule; ADR-0020, built 2026-12-24); also serves the folded-in assistant at `/assistant`; PostgreSQL only (phases 1 to 5 built 2026-09-23; security review 2026-09-24 with 17 fixes on the branch, see `docs/history/2026-09-24-adr-0010-security-review.md`; ADR Accepted 2026-09-24 on David's Go/No-Go) | 8600 |
| `packages/payprobe_common` | Shared: `agent_toolkit` (tool layer + scoped dispatch), `rest_backend`, `llm_provider`, `crypto` (SecretBox, masks), `redact` (the one payload redactor), `auth_roles` (`require_roles`) | — |
| `packages/report_service` | Shared report/gates/provenance library (orchestrator imports it) | — |
| `packages/portal` | Angular 22 UI (standalone components, signals, `pp-*` design system) | 4200 |

Infra (compose, nginx, grafana, redis) is under `infra/`. Historical
build specs and working notes live in [docs/history/](docs/history/); ADRs are
in `docs/adr/`.

## Running tests — the rules

- Always from `packages/` with `PYTHONPATH=packages` (or use the Makefile:
  `make test`, `make test-<pkg>`). Sibling packages import each other
  (`worker`, `payprobe_common`, `report_service`) by path, not installation.
- Python deps that are NOT installed by default:
  `structlog httpx "mcp[cli]" aiohttp pycryptodome pyjwt asyncpg pytest pytest-asyncio`
  (+ `fakeredis` for the Redis-path tests; `nats-py` for the ADR-0006 NATS
  tests; `aiokafka` for the ADR-0015 Kafka tests; `fastavro` for the ADR-0016
  Avro tests; both come with `pip install -e "worker[kafka]"`). Do NOT `pip install iso8583`: the worker ships its own codec and the
  PyPI name resolves to an unrelated project whose sdist does not build.
  Missing `pycryptodome` fails every EMV/ARQC/payShield/VISA crypto test
  with ModuleNotFoundError — that is **environmental, not a regression**. Same
  for missing `aiohttp` (test_cybersource_sim collection) and missing `nats-py`
  (the NATS adapter/responder/flow suites — they skip, not fail, on absence)
  or `aiokafka` / `fastavro` (the Kafka and Avro suites skip the same way;
  `test_kafka_live` runs only with `KAFKA_TEST_BOOTSTRAP` set, see
  `docs/adapters/kafka.md`). Before 2026-12-03 CI installed the worker without
  its `kafka` extra, so the Kafka suites skipped there; the ADR-0016 branch
  fixed the CI install.
- If cross-package collection ever produces import collisions, run suites **per
  package** — that is the known-safe mode (and what CI does). `test_payshield_e2e`
  can flake when run with the whole worker suite (shared simulator state); it
  passes alone. In one combined session the agent-hub conftest skips **every**
  collected test when its PostgreSQL is unreachable: a fast "N skipped" run is
  "database down", never green. The agent-hub and insight-service suites need
  a reachable Postgres (compose does not publish 5432; forward it first). The
  agent-hub suite **truncates its database before every test**: it defaults to
  its own `payprobe_test` (created on demand); never set
  `AGENT_HUB_TEST_DATABASE_URL` to the platform's `payprobe` database.
- The MCP registry has a **generated portal catalog**: after touching
  `mcp_server/registry.py` or `prompts.py`, run
  `python packages/mcp-server/scripts/gen_catalog.py` or
  `test_catalog_generated` fails by design.
- The Angular portal often cannot be built in AI sandboxes (node_modules
  contains absolute symlinks from the machine that installed it). Portal
  changes require a real `npm run build` on the host — say so explicitly
  rather than claiming verification.

## Invariants — do not break these

1. **Edge semantics are per graph level.** In scenarios and participant flows
   an edge means *"then"* (control flow, `source_port` matters). In networks
   an edge means *"sends traffic to"* (wiring; start order = topological sort,
   callees first). Never blur them; validators enforce the node-kind
   partitions of `NodeKind` (scenario-only `call`/`init`, flow-only
   `trigger`/`reply`/`state`/`relay`, network-only
   `participant`/`scenario`/`simulator`/`group`). Inside a loop container
   (ADR-0014, `Step.parent`) an edge never crosses the box except the loop's
   own `loop` edge; a failure leaves a step only through its `error` port or
   its `on_failure` route, resolved in one place (`_after_outcome` in
   `worker/engine/runner.py`).
2. **Every assistant write is reversible from data.** The change journal
   records `before` state; restore is a pure function of
   (resource, key, before) — JSON-serializable, replayable by any replica.
   Never register a write tool without journalling + a `restore_one` branch.
   Update and delete handlers record **before** they write (agent-hub
   persists the record write-through, so a process that dies mid-wake
   still leaves every `before` behind, and a record that cannot be
   persisted refuses the write). Keep that order.
3. **The assistant tool layer lives ONCE** in
   `payprobe_common/agent_toolkit.py`. A new tool/domain = one handler there +
   one primitive op in each backend (`StoresBackend` in scenario-service,
   `RestBackend` in payprobe-assistant). Never re-grow per-service copies —
   that drift caused real bugs twice.
4. **Port planning (or subject claim) happens before anything binds.** One
   instance per (host, port), collisions are a 409 *before* any listener
   starts, partial starts roll back completely (across the fleet too). Fleet
   endpoint discovery matches by planned port — fixed listen ports are required
   for cross-host wiring. **NATS participants are port-less** (ADR-0006):
   broker-mediated, they claim `(server, subject, queue_group)` instead of a
   port. Same subject + same queue group across instances is legal fan-out;
   the same subject with **no** queue group claimed twice is the 409. NATS
   downstreams reach callees by subject via the broker, so port-less instances
   are simply skipped by the fleet port→host wave index. **Kafka participants
   are port-less too** (ADR-0015): they claim `(cluster, topic, group_id)`.
   Instances of one flow share a group (partitions split); two flows on one
   topic are legal only when both name a `group_id` explicitly, otherwise 409.
   PayProbe runs no Kafka broker: it connects to the operator's cluster.
5. **Stop-ownership.** A network run stops only what it started: simulators it
   found already running are never torn down (`simulators` = started-by-run
   vs `simulator_ids` = health set). Readiness (`_run_health`) counts *all*
   referenced pieces.
6. **Guardrails live in the tool layer, not the prompt.** Builtins can't be
   deleted; referenced connections can't be dropped; the model proposes, the
   registry is the bouncer. "Referenced" is answered by the registry's index
   (`GET /connections/{name}/usage`, the run's own rule, ADR-0022), through
   the one backend op `connection_usage`; the handler refuses when the
   registry cannot answer. Do not bring a text search back. **The question
   is asked before the route, never by it** (ADR-0022 item 24, Decisions 62
   to 64): `DELETE /connections/{name}` answers 204 for a connection in use
   because the journal revert of a created connection deletes through it
   (invariant 2). The three callers ask: the tool-layer handler, the MCP
   tool `delete_connection` (stdlib only, it cannot import
   `payprobe_common`; it deletes only on the usage of that very connection
   with an empty list, takes no argument that skips the question, and
   quotes the name as one path segment) and the Connections page, which
   shows who uses a connection before a delete and a rename and lets the
   person decide. A new caller that deletes a connection for a model asks
   the usage first and fails closed. Do not guard the route without a way
   for the revert, and do not give a tool a `force`.
7. **Connections have a single `port`** for both directions (`listen_port` is
   legacy, folded on read, self-heals). Direction is `mode`. Per-environment
   values come from the override matrix — the connection is the shape, the
   matrix is the values. A connection may name one `service` (ADR-0022):
   registry metadata, listed in `_NON_ADAPTER_KEYS`, `_SKIP_CONN_KEYS`,
   `env_migration.NON_ADAPTER_KEYS` and the portal's `META_KEYS`, so no
   worker sees it. The service record holds no address and no secret, and
   which connections and scenarios belong to a service is derived, never
   stored on it. **How a step reaches a connection lives once**, in
   `payprobe_common/connection_resolution.py`; the orchestrator and the
   registry's coverage index both call it. Never write the rule a second
   time. **Which scenario documents a run build wires lives once too**, in
   `_wired_documents` (`orchestrator/api/main.py`): the scenarios and, with
   `PAYPROBE_WIRE_SUB_SCENARIOS=1` (default off, ADR-0022 item 23), the
   `call` sub-scenarios under `subflows`, each document once. The four
   `_attach_*` passes and the load refusals call it. A new pass over the
   steps of a run calls it too and never loops over `subflows` itself: one
   sub-scenario document is shared by the scenarios of a run, and a step
   wired twice is read as a step of another type. Do not turn the default
   on without the owner's word (item 45). A run is stamped with the services it reached (`runs.services`,
   read from the wired run, a column of its own so no sign-off hash moves);
   the status board `service_status` is a projection of finished runs that
   only `record_service_status` writes. **A build is declared, frozen at
   run start and never read again** (phase 5): `builds` on the service
   record is written only by `PUT|DELETE /services/{name}/builds/{env}`
   (`ServiceStore.update` keeps it, never drop it there); the orchestrator
   reads it once in `_declared_builds` when a run starts and writes it into
   the stamp; the board and `provenance()` read the stamp, never the
   registry. A stored sign-off is never hashed again. No tool declares a
   build (`mcp-server/tests/test_no_contract_tool.py`). **Many services
   are written as one batch** (phase 6): `POST /services/import` is a dry
   run unless `apply=true`, writes all of a file or none of it in one save
   (`ServiceStore.import_services`, never a loop over `create`), and a
   replace goes through `_overwritten`, the function a save of the record
   uses, so builds are kept in one place. The file carries service records
   only: no build, no membership, no secret. No tool names the import
   route (same test). `service` on `POST /runs` is a
   selector of its own: with another selector it is a 400, and it never
   falls back to another selection. `with_dependents` is a flag beside
   `service` only (400 alone); the set comes from
   `GET /services/{name}/impact`, and a registry without that route is a
   502, never a run of the service alone. **A request is a one-step scenario**,
   never a record of its own: the index marks it (`request_mark`). Send
   (`POST /playground/send-step`) builds the step with the run's own build
   (`_resolve_run_covered`) and runs it in the run's step runner; it keeps
   no run record, stamps nothing, files no board row and needs a named
   environment. Which actions a connection offers is answered by
   `connection_resolution.targets_for_type` (the inverse of
   `target_type_key`, same file) through `GET /connections/{name}/actions`.
   No tool sends a step (`mcp-server/tests/test_no_send_step_tool.py`).
   **A contract is a reference, never what is sent** (phase 4): an OpenAPI
   file is kept per connection in `contracts.json` (scenario-service), and a
   run and Send do not read it. The connection's own `actions` stay the one
   home of what an `http` step sends; adding an operation writes the action
   there and saves a one-step scenario. **What an `http` action sends lives
   once**, in `payprobe_common/http_actions.py` (`resolve_action`,
   `template_key`, `query_and_body`): the worker's `http` adapter and the
   coverage view both call it. Never write that rule a second time, and
   never read a contract in the orchestrator or the worker. No tool uploads
   or deletes a contract or adds its operations
   (`mcp-server/tests/test_no_contract_tool.py`). A value sent as a query
   parameter is in the URL: the echo carries it as `query` (redacted by
   name) and the HTTP client's log line passes `redact.redact_log_text`.
8. **Secrets never round-trip in plaintext.** SecretBox encrypts at rest,
   APIs mask, the vault page never reveals. Don't "fix" masking. Outside a
   dev `PAYPROBE_ENV` the services that store secrets refuse to start
   without `PAYPROBE_SECRET_KEY` (ADR-0019); a new file-backed store that
   holds secrets calls `reencrypt_on_load` and `require_secret_key` applies.
   Since 2026-12-26 (ADR-0021 phase 0) the registry answers connections,
   environments and NATS servers **masked**. A mask is a reference, by
   fingerprint, to a secret the store already holds: a save resolves it,
   only in a secret-named field, and an unresolved mask is a 400. The clear
   documents are served under `/material/...` to the runtime only
   (`orchestrator` and `payprobe-assistant` service tokens, on-behalf-of
   tokens); user tokens and the MCP server get 403. The orchestrator reads
   them through `_http_get_json`, nowhere else. An adapter is never built
   from a configuration that holds a mask (`AdapterRegistry._config_for`).
   A new route that returns a registry document masks it; the sweep in
   `scenario-service/tests/test_secrets_masked.py` reads every GET route
   with a canary secret.
   **Stored or shown message payloads go through one redactor**,
   `payprobe_common/redact.py` (traces, a simulator's recent requests, the
   proxy capture, Playground history). A new place that keeps or shows a
   payload calls it; never write a second field list. Since ADR-0021 phase 1
   it **removes** PIN, PIN block, CVV, track data, payment keys and HSM
   command data (the stored value is `[removed:<kind>]`, no length); card
   numbers keep first 6 and last 4, expiry and secret-named keys keep stars.
   Do not turn the marker back into stars: code that asks "was this masked?"
   uses `redact.is_masked` / `is_removed`.
9. **Agents get tools only through a scoped toolkit** (ADR-0010). A heartbeat
   holds no service client, base URL or token of its own: it calls
   `payprobe_common.agent_toolkit.scoped_dispatch` behind a `ToolScope` built
   from the agent's *published* spec (allowlist, mode, write scope), acting
   under an on-behalf-of JWT for the invoking user (`act` claim, never `svc`).
   Allowlist, tiers, write scope, result caps and the untrusted-data envelope
   are enforced there, never in prompts. The REST backend and the provider
   caller live once, in `payprobe_common` (`rest_backend`, `llm_provider`).
10. **No agent side effect without journal and gate.** Every agent write is a
    journalled toolkit write (invariant #2 applies); `plan` mode records
    *proposed* calls instead of executing; `full` mode outside `mock` needs an
    `approval` node on **every path** to it, checked when a workflow is
    published and again by the engine over the edges that actually fired
    (a gate a condition skipped, or one crossed on its `rejected` edge, gates
    nothing). A write or execute `tool` node needs that gate **whatever its
    `environment` label says** (since 2026-12-25: the label narrows the write
    scope, it is not proof of where the call lands; do not bring the `mock`
    exemption back for tool nodes). A `full` heartbeat needs a human behind it: a user with an
    invoke role, or an approved gate; service tokens and event / schedule /
    webhook wakes are refused, and a `full` agent cannot carry an unattended
    trigger. Agents are autonomous only inside one bounded heartbeat (per-wake
    limits, daily budget = schedulability, global pause, which stops tool
    nodes too). **A workflow `run` node (ADR-0020) is the only way a workflow
    starts a platform run, and it is not a tool:** never add `start_run`,
    a cancel or a network start/stop to `agent_toolkit.REGISTRY`. It is
    always below an approved gate (no `mock` exemption), its request is
    frozen when the gate is requested and names registry content by id (no
    inline environment, scenarios or data rows), and the engine stops only
    the platform runs it started (invariant #5's rule, for workflows). A
    workflow started by its own trigger (event, schedule) holds no roles
    until a human approves a gate in that run; below it the run acts as that
    approver. Secret-named values are masked before any model or API viewer
    sees them (invariant #8 applies to heartbeat records).
11. **A security run opens no socket outside a signed scope** (ADR-0021,
    phase 1 built 2026-12-26; the module is optional, `PAYPROBE_SECURITY_MODULE`
    default `0`, every `/security/*` route answers 404 when off). The fences,
    all in code, none in a prompt or the portal:
    - **Class.** An environment is attacked only when its class is `test`.
      Production and unclassified are refused, with no override. The class is
      the last `class_changed` row of the audit chain, set by a human `admin`
      through `PUT /security/environments/{name}/classification` and bound to
      the registry record's `registry_uid` (store-managed in scenario-service;
      a document can never carry `registry_uid` or `classification`). Bundled,
      seeded and inline environments are always unclassified.
    - **Record.** A run needs an approved authorisation record inside its
      window: exact `{scheme, host, port}` targets, addresses frozen at
      approval, immutable afterwards. The approver is neither the creator
      nor the starter (the creator may start), and each is a person: a
      service token, an on-behalf-of token and the static bearer get 403. Provider hosts are
      refused by a list in code (`security_scope.PROVIDER_DOMAINS`).
    - **Guard.** The orchestrator signs the scope; `AdapterRegistry` verifies
      it and binds it to the adapters. Every site that dials calls
      `security_scope.guard_connect` (or `guard_unscoped` where no scope can
      reach). `worker/tests/test_security_guard_coverage.py` walks the
      sources and fails on a dial without one: a new adapter adds the guard
      or a reasoned exemption there. Inside a security run only `tcp` and
      `http` steps exist, redirects are off, and load workers and flow hosts
      refuse a scope.
    - **Nothing sensitive is kept.** A security run's stream and summary pass
      the one redactor, and the worker keeps no frame bytes for it (no hex in
      the wire journal, the wire log or `raw_log`), drops the trace's cut
      request / response lines and redacts assertion values by their field
      path (`redact.redact_at`). A new place that shows a payload of a
      security run as text (a hex dump, a cut JSON line) is a leak: keep it
      structured so the redactor can read it by field, or do not keep it.
    - **Attack options.** An option that makes traffic hostile is listed in
      `security_scope.ATTACK_OPTIONS` and works only under a scope that names
      its technique (`scope_required` otherwise); every ordinary entry point
      answers 400 for it. Never add a hostile behaviour as a plain config
      flag.
    - **Untrusted identity.** With dev claims, a dev `PAYPROBE_ENV` or the
      placeholder `AUTH_JWT_SECRET`, only loopback targets are accepted and
      audit rows say `dev`.
    - **Audit.** `security_audit` is append-only (SQL triggers, no update or
      delete path); the stop latch and the class are derived from it. Do not
      add a table or a setting that can change either without a row.
    - **No model.** No tool in `agent_toolkit.REGISTRY` or the MCP registry
      starts or stops a security run, approves a record, sets a class or
      resumes (`mcp-server/tests/test_no_security_tools.py`).
    - **Empty by default.** No record, class or test card range ships
      installed; examples go under `examples/security/`, which no seeder
      reads. No attack technique is built yet (phase 2).

## Operational gotchas

- **Trace capture is OFF by default** (buffer churn under load). Empty
  Network Trace ⇒ resume capture first (portal button, `set_trace_capture`
  MCP tool, or `POST /participants/capture`).
- **Sign-off approval needs a person**: `POST /signoffs/{id}/approve` takes a
  user token with `admin` or `operator`. A service token, the static bearer
  and an on-behalf-of token get 403, and no MCP tool approves (removed
  2026-12-26). Do not add one back: no model decides a gate. Certify
  (`POST /runs/{id}/certify`) needs the same roles from a user and still
  accepts a service token.
- **The security module's store is `SECURITY_DB`** (SQLite, set to
  `/data/security.db` in every compose file). In memory the orchestrator
  logs one WARNING at start and the page shows a banner; records and the
  audit chain are then lost on restart. A dev stack (`PAYPROBE_ENV: dev`,
  the compose default) accepts loopback targets only: that is by design,
  not a bug to fix.
- **Test connection resolves a mask only for a person** (a user token, dev
  mode, the static bearer). The MCP server and an agent's on-behalf-of token
  are refused when the configuration holds a mask, so a model cannot name a
  host and have a stored secret sent there.
- `requires_topology` on runs is a **historical field name** — it takes a
  network(-flow) id. Topologies were absorbed by networks (ADR-0004);
  migration reused ids on purpose.
- Fleet hosting is **opt-in**: `NETWORK_FLEET=1` *and* ≥1 `worker.flow_host`
  heartbeating on Redis; otherwise networks start in-process (dev/CI default).
- The in-process assistant reaches the orchestrator via `RUN_API_URL`
  (compose sets `http://orchestrator:8100`) for its runtime-read tools.
- scenario-service and payprobe-assistant Docker images build from the
  **`packages/` context** (they ship `payprobe_common`); the orchestrator
  builds from repo root. Don't "simplify" contexts back.
- File-backed registries live beside the SQLite db (`:memory:` in tests);
  `ORCH_RUNTIME_FILE` persists the running network so a restart re-launches it.
- The dashboard has TWO health panels: "Endpoints" (client-side probes from
  RuntimeConfig) and "System health" (orchestrator `/status` services map).
  A new service must be added to both, plus Settings→Endpoints.
- **Provider connections marked `external: true`** (the real Stripe/Adyen/PayPal
  sandboxes a provider pack installs) are **refused by load runs by design**
  (ADR-0009 — load-testing a provider's sandbox violates its ToS). Don't "fix"
  the 400; point the load at the provider simulator (saved-simulator `kind`
  `stripe`/`adyen`/`paypal`). This refusal and the database-probe one
  (ADR-0012) read a scenario's own steps; the steps of a `call`
  sub-scenario are read only with `PAYPROBE_WIRE_SUB_SCENARIOS=1`
  (ADR-0022 item 44, open). The `/diagnostics` **providers layer** reports
  each one as credential-set / token-obtainable / reachable. Provider specifics
  live in the pack's *data*, never in a per-provider adapter class — the `http`
  adapter (+ oauth2/form) and the generic `mcp` adapter cover them. See
  [docs/authoring-a-provider-pack.md](docs/authoring-a-provider-pack.md).

## Where knowledge lives

- `docs/ATLAS.md` — architecture with reasoning + roadmap (the companion to
  this file).
- `docs/adr/` — twenty-two ADRs; 0001 (fleet), 0004 (networks) and 0006 (NATS)
  are fully implemented, 0002 (proxy tap/intercept/stub) through stage 2 with
  only TLS deferred (now specced as 0008, proposed), 0005 (insight service)
  built as advise-only, 0007 (playground) backend built, portal page written
  2026-07-16 but still owed a host build + click-through, 0009 (payment-provider
  integration — PSP simulators/packs + generic `mcp` client adapter + signed
  webhook emission) implemented, portal presets owed a host build, 0010 (agent
  registry + orchestration) proposed, phases 1 to 5 built 2026-09-23 (registry,
  heartbeats, workflow engine + approvals, wake sources, alert webhook, egress
  allowlist, injection pack, quotas, regression post-check, insight tools,
  sign-off annotation, assistant alias removed), security review 2026-09-24
  and **Accepted** the same day on David's Go/No-Go, 0011 (one ISO 8583
  codec in `payprobe_common` + one field dictionary + binary/BCD/EBCDIC on
  the live wire) **Accepted** 2026-09-24, phases 0 to 5 built the same day on
  `feature/adr-0011-iso8583-codec`; `PAYPROBE_ISO8583_FORMAT_ENCODING`
  default on after a real-environment run, `0` is the escape hatch, 0013
  (MAC on DE 64/128 + EMV DE 55 awareness on the wire, simulator keys by
  reference) **Accepted** 2026-09-25, phases 0 to 4 built the same day, all
  opt-in by config, 0012 (real `db_probe`
  adapter: PostgreSQL + SQLite, session-enforced read-only, named queries
  as connection data, opt-in writes with cleanup, run-level fixtures)
  **Accepted** 2026-09-25, phases 0 to 4 built the same day (adapter, writes
  with cleanup, load refusal, diagnostics layer, run fixtures default on,
  portal editor built; click-through owed), 0014 (loop node as a canvas
  container + `error` ports + per-step `on_failure`: stop / next / break /
  ignore; handled failures may pass the run as step status `handled`)
  **Accepted** 2026-11-12, phases 1 to 3 built the same day, host
  click-through owed, 0015 (Kafka adapter family on the operator's existing
  cluster: produce / request-reply / consume, responder simulator, flow
  participants with a topic claim, admin page, diagnostics layer; no broker
  in the stack) **Accepted** 2026-12-02, phases 0 to 6 built 2026-12-02/03,
  verified against a real broker, host click-through owed, 0016 (Avro codec
  on Kafka with the team's Schema Registry, read only: Schema-Registry
  framing, JSON value mapping, decode never raises, registry checked by Test
  and diagnostics; no registry in the stack) **Accepted** 2026-12-03, phases
  0 to 5 built the same day, verified against a real broker and registry with
  a foreign Avro client, host click-through owed, 0017 (connection wizards
  in one shell: "+ New connection" type picker, guided ISO 8583 / payShield /
  NATS / Kafka setup proven by a live check, read-only
  `POST /connections/claim-check` for a listener's port or a subscriber's
  subjects, payShield Test returns the NC detail) **Accepted** 2026-12-03,
  phases 1 to 4 built the same day, host click-through owed, 0018 (captured
  traffic as a runnable regression baseline: proxy capture and Playground
  saves pair each response with its request per connection, tokenize the
  request so it runs again, and turn the recorded response into field-level
  assertions; masking adds DE 34 / 36 and the DE 55 card tags) **Accepted**
  2026-12-12, phases 0 to 6 built the same day, host click-through owed,
  0019 (`PAYPROBE_SECRET_KEY` required outside a dev `PAYPROBE_ENV`,
  file-backed stores encrypt old plaintext on load, secret variables
  encrypted) **Accepted** 2026-12-12, 0020 (workflow `run` nodes: a scenario
  run or a load run started by the engine below an approved gate, request
  frozen at the gate and by reference only, verdict as data, engine stops only
  what it started; workflow triggers on events and schedules with the fences
  `paused` / `duplicate` / `max_active` / `own_run`, role-less until a gate)
  **Accepted** 2026-12-24, phases 1 to 4 built the same day, a run against a
  live stack and the host click-through owed, 0021 (security test module:
  authorisation record, signed scope checked where the socket opens, ten
  checks, findings with a retest, a security gate) **Accepted** 2026-12-26,
  phase 0 (five platform fixes: masked registry reads with `/material/`
  routes for the runtime, one payload redactor for traces, the `matches`
  assertion, a human role on sign-off approval, sign-offs and schedules
  persisted in compose) built the same day and merged, phase 1 (safety:
  environment class, authorisation records with two-person approval, the
  signed scope and its guard at every dial site, stop-all, the audit chain,
  the Security menu group with Overview, Authorisations and Audit) built the
  same day behind `PAYPROBE_SECURITY_MODULE`, merged 2026-12-27 (PR #29),
  host click-through with two real users owed, phase 2 (the first four checks
  mac_tamper / webhook_forgery / cross_tenant / data_leak, the findings ledger
  with retest and risk-acceptance, the `security` gate folded into certify, the
  `/security/checks` + `/findings` API, `examples/security/` recipes, the
  portal Runs + Findings tabs with the Start form) built on
  `feat/adr-0021-phase-2` 2026-12-27, backend green (worker 1064, orchestrator
  + report 761) and the host `npm run build` verified clean, only the
  running-stack click-through owed, 0022 (service registry: a thin `Service`
  record in scenario-service, membership as the one field `service` on the
  connection, interfaces and covering scenarios derived by the run's own
  step-resolution rule in `payprobe_common/connection_resolution.py`, empty
  on a fresh installation, no model tool) **Accepted** 2026-12-27, phase 1
  (store, routes, coverage index, the Services page with the assignment
  panel, the Service field in the connection editor and the four wizards)
  built the same day, merged 2026-12-27 (PR #30), host click-through owed,
  phase 2 (run stamp `services`, run by service on `POST /runs`, schedules,
  the MCP `run_scenario` and workflow `run` nodes, the status board
  `GET /services/status` with chips and a Run control on the Services page,
  the read tools `list_services` / `get_service`, the connection delete
  guard on the index) built the same day, merged 2026-12-27 (PR #32), host
  click-through owed; **revised 2026-12-27** on David's word that the
  registry is "like a Postman with collections of methods call": a service
  is a collection of **requests**, and a request is a scenario with exactly
  one step, an action step (no new record); phase 3, the collection (the
  request mark in the index, `GET /connections/{name}/actions`,
  `POST /playground/send-step`, the Requests section and the request editor
  on the Services page) built the same day, merged 2026-12-28 (PR #33), backend
  green (orchestrator 766, scenario-service 532, mcp-server 192,
  payprobe-assistant 73, agent-hub 275, worker 1064), portal build clean and
  clicked through headless against a scratch stack, host click-through
  owed; two findings open for David at that time (a run does not wire the
  steps of `call` sub-scenarios, built behind a setting 2026-12-30; the
  REST and MCP connection delete ask no usage);
  phase 4, contracts fill the collection (an OpenAPI 3 file per `http`
  connection in `contracts.json`, `PUT|GET|DELETE
  /connections/{name}/contract`, `POST /connections/{name}/contract/requests`,
  `GET /contracts`, operation coverage on the Services page, the `http`
  action keys `query` and `body_omit`, the connection's own actions in the
  scenario editor's Action list) built 2026-12-28, merged the same day
  (PR #34), backend green (scenario-service 578,
  worker 1069, orchestrator + report 816, mcp-server 195, payprobe-assistant
  73, agent-hub 275), portal build clean and clicked through headless
  against a scratch stack with real sends, host click-through owed; the
  gRPC, ISO 8583 and Avro contract kinds (item 21) are open; phase 5,
  dependencies, builds and provenance (a declared build per service and
  environment through `PUT|DELETE /services/{name}/builds/{environment}`,
  the run stamp entry `{scenario_ids, build, source, set_by, set_at}`,
  `provenance.services` and `system_under_test` in new sign-offs, `build`
  on the rows of `GET /services/status`, `GET /services/{name}/impact`,
  `with_dependents` on `POST /runs`, schedules, the MCP `run_scenario` and
  workflow `run` nodes, the Builds panel and the block "If this service
  changes" on the Services page, and the New service wizard at
  `/services/new/wizard` in the shell of ADR-0017) built 2026-12-28, merged the same day
  (PR #35), backend green (scenario-service 603,
  orchestrator + report 845, mcp-server 198, payprobe-assistant 73,
  agent-hub 276, worker 1070), portal build clean and clicked through
  headless against a scratch stack with a real run and a certify, host
  click-through owed; phase 6, bulk registration (`POST /services/import`
  for a services file, a dry run unless `apply=true`, `on_conflict` `fail`
  / `skip` / `replace`, all or nothing in one save, `GET /export/services`,
  the import wizard at `/services/new/import`, Import and Export on the
  Services page) built 2026-12-29, merged the same day (PR #36),
  backend green (scenario-service 638, mcp-server 201; no other backend
  package changed), portal build clean and clicked through headless
  against a scratch registry, host click-through owed; item 23 (a run
  wires the steps of `call` sub-scenarios: `PAYPROBE_WIRE_SUB_SCENARIOS`,
  default off, `_wired_documents`, the load refusals on the wired
  documents, a WARNING that names what the setting would change,
  `sub_scenarios_wired` on `GET /system` and the System panel) built
  2026-12-30, merged the same day (PR #37), orchestrator + report
  875, checked on a scratch registry and orchestrator with two loopback
  listeners, off and on; item 24 (the delete of a connection in use
  outside the assistant: the MCP tool `delete_connection` asks
  `/connections/{name}/usage` first and refuses, the Connections page shows
  who uses a connection before a delete and a rename, the route stays
  unguarded for the journal revert) built 2026-12-30 on
  `fix/adr-0022-connection-delete-guard`, mcp-server 229, scenario-service
  640, payprobe-assistant 74, portal build clean and both dialogs seen
  headless against a scratch registry, host click-through owed; open:
  item 21 (other contract kinds), item 43 (membership by file), item 44
  (the load refusals with the setting off), item 45 (the default of the
  setting, the owner's run first), item 46 (unquoted path arguments in the
  MCP tools), item 47 (the usage of what is not a scenario);
  statuses in the files are kept truthful.
- `.claude/skills/payprobe-run-and-operate`, `payprobe-config-and-flags` and
  `payprobe-agents` — operator-grade API/env-flag/agent reference, kept current.
- `docs/history/` — finished build specs, plans and working notes (accurate at
  the time of build; the code has moved past some of them).
- `docs/history/project-review.md` — the hardening review and what it changed.
- `docs/history/2026-09-23-agent-hub-handoff.md` — ADR-0010 (agent-hub)
  state of play: what phases 1 to 4 built, what is verified (including the
  first real-provider wake), what is owed in order. Start there before touching
  `packages/agent-hub`; operate it with the `payprobe-agents` skill.
