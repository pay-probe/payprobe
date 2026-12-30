---
name: payprobe-run-and-operate
description: >
  Running, deploying and operating PayProbe: docker compose bring-up, service/port map,
  readiness checks, starting/watching/stopping functional runs and load runs, simulators +
  chaos dial, participant flows/network flows, schedules, where every artifact lands
  (runs.db, runtime.json, simulators.json, scenario-service JSON registries), the
  migration/deploy runbook, and the reconcile operation for stranded load runs (POST /load-runs/reconcile). Load this skill when the
  task involves: "docker compose up", "which port is X on", "start a run", "run won't
  stop", "reconcile stranded load runs", "HTTP 424", "where is the data stored",
  "restart lost my simulators/schedules", "deploy the migration", "reconcile",
  "WebSocket stream", "JUnit export", or "topology won't start / port collision".
---

# PayProbe — Run and Operate

Runbook for bringing the platform up, driving runs through their lifecycle, and knowing
what lands where on disk. All commands are relative to the repo root unless noted.
Facts verified against the repo on 2026-07-03.

**When NOT to use this skill:**

| You are trying to… | Use instead |
|---|---|
| Recreate the dev environment / install deps / build the portal | `payprobe-build-and-env` |
| Interpret `/diagnostics`, `/status`, or a failing run's diagnosis | `payprobe-diagnostics-and-tooling` |
| Understand what a flag/env var means or add a new one | `payprobe-config-and-flags` |
| Decide whether a change is safe to ship | `payprobe-change-control` |

Jargon used below: a **functional run** executes test scenarios once and reports
pass/fail; a **load run** drives one transaction repeatedly at a target TPS
(transactions per second); a **simulator** is an in-process responder that stands in for
a payment host (e.g. a card scheme switch); a **participant flow** is a listening
stand-in whose replies are computed by walking a flow graph; a **topology** is a set of
participant flows started/stopped as one unit.

## 1. Bring-up

One command runs the entire platform, in MOCK mode by default (in-memory adapters, no
payment hardware or secrets needed):

```bash
docker compose -f infra/docker/docker-compose.yml up --build
# then open http://localhost:8080
```

`infra/docker/docker-compose.mock.yml` is superseded — it defines no services and exists
only so old references don't break. Compose project name is `payprobe`.

### Service and port map (compose defaults; every port overridable via the env var shown)

| Service | Container port | Host port (env var) | Notes |
|---|---|---|---|
| portal (nginx) | 80 | 8080 (`PORTAL_PORT`) | Angular UI + reverse proxy (see below) |
| scenario-service | 8000 | 8000 (`SCENARIO_PORT`) | scenarios + config registries |
| orchestrator | 8100 | 8100 (`ORCH_PORT`) | runs, load runs, simulators, network flows |
| mcp-server | 8200 | 8200 (`MCP_PORT`) | MCP Streamable HTTP at `/mcp`, health at `/healthz` |
| auth-service | 8300 | 8300 (`AUTH_PORT`) | JWT issuance: `POST /token` |
| assistant | (inside agent-hub) | `/api/assistant/` → `agent-hub:8600/assistant` | config agent + LLM gateway; no container of its own since 2026-09-23 (ADR-0010 D2) |
| insight-service | 8500 | 8500 (`INSIGHT_PORT`) | advisory ML insights (ADR-0005): failure categorization/explanation, outcome prediction; read-only, never gates |
| postgres | 5432 | **not published** | schema in `infra/postgres/init.sql`; see gotcha #3 |
| redis | 6379 | **not published** | event backbone + load bus; see gotcha #4 |
| prometheus | 9090 (`PROMETHEUS_PORT`) | 9090 | `--profile observability` only |
| grafana | 3000 (`GRAFANA_PORT`) | 3000 | `--profile observability` only |

Compose profiles: default = the working end-to-end mock stack (postgres, redis, auth,
scenario-service, orchestrator, mcp-server, assistant, portal). `--profile full` adds
placeholder stubs (report-service, helper-*) that return 501. `--profile observability`
adds Prometheus + Grafana (pre-provisioned "Load & Service Health" dashboard).
`--profile tools` = one-shot worker CLI (`docker compose run --rm worker`).
`--profile load` = the external load-worker container (section 4).

The portal's nginx (`infra/nginx/nginx.dev.conf`) proxies: `/api/auth/*` → auth-service,
`/api/scenarios/*` → scenario-service, `/api/assistant/*` → assistant, `/api/orch/*` →
orchestrator (with WebSocket upgrade + 3600s read timeout for long run streams). So the
browser only ever talks to :8080; `curl` examples below talk to the services directly.

### Readiness checks

```bash
curl -fsS localhost:8000/ready      # scenario-service: data store answers
curl -fsS localhost:8100/health     # orchestrator liveness (+ backbone type)
curl -fsS localhost:8100/ready      # orchestrator readiness: run_store + redis (503 when not)
curl -s   localhost:8100/status | jq .status   # aggregated: all services + redis + mcp + assistant + insight
curl -s   localhost:8100/system | jq           # runtime posture: auth gate, sandbox, durability
```

### Model insights (insight-service :8500 — advisory only)

```bash
curl -s localhost:8500/status | jq                    # corpus size, model versions, Brier self-score
curl -sX POST localhost:8500/train | jq               # incremental ingest + refit (idempotent)
curl -s localhost:8500/insights/failures/<run_id> | jq '.failures[] | {category,novel,explanation}'
curl -s localhost:8500/insights/predictions | jq '.predictions[:5]'   # riskiest scenarios first
```

Self-training runs on `INSIGHT_TRAIN_INTERVAL_SEC` (compose: nightly). The learned
categorizer only activates with the `[ml]` extra (scikit-learn) + a ≥50-failure corpus;
otherwise everything is the deterministic heuristic/frequency baseline — by design, not
a fault. Output is a model OPINION: it never gates runs or sign-off. Also exposed as MCP
tools (`get_run_insights`, `list_insight_predictions`, `train_insights`) and assistant
tools of the same names.

Predict step in scenarios: a `call` node on target `insight` (adapter `insight`,
connection base_url defaults to $INSIGHT_API_URL). Actions: `categorize` {text[,
model_id]} · `explain` {text[, model_id]} (adds why/fix/explanation) ·
`predict_outcome` {scenario_id[, environment]} · `model_status` (pre-flight:
custom_model_active etc.) · `train` (pipeline retrain). Inference hits POST
/infer, is side-effect-free (not logged into prediction self-scoring), and
exposes ${step.response.category|p_fail_next|...} for if/switch branching;
gates never see it. model_id pins one registered model over the active chain.

Corrections (human-in-the-loop): `POST /insights/corrections`
`{run_id, scenario_id, step_id, label}` — the label becomes ground truth
(never overwritten by retrains) and feeds the reserved "Operator corrections"
dataset; also available as "teach the model" in the run report's why-panel.

Custom training (Model Studio, portal `/model-studio`): upload labeled datasets
(`POST /datasets` — JSON rows or CSV `text,label`), train a supervised categorizer
(`POST /models/train` — reports holdout accuracy), activate it
(`POST /models/{id}/activate`; `none` deactivates). Active custom model outranks
auto-clusters outranks heuristics; artifacts persist in `INSIGHT_DATA_DIR` and
reload at boot.

`/status` reports `disabled` (not `down`) for intentionally-unconfigured deps (e.g. no
`REDIS_URL` single-node), and that does not degrade overall status.

### Auth posture

With `PAYPROBE_ENV=dev` (the compose default) the API gate is open — plain `curl` works.
In hardened deployments (`PAYPROBE_ENV != dev`) every call needs a bearer token:

```bash
TOKEN=$(curl -s -X POST localhost:8300/token -d username=admin -d password=admin | jq -r .access_token)
curl -H "Authorization: Bearer $TOKEN" localhost:8100/runs
```

## 2. Functional run lifecycle

### Start

`POST /runs` (orchestrator). Body = `CreateRunRequest`; pick the scenario source with
exactly one of the selectors:

```bash
curl -s -X POST localhost:8100/runs -H 'Content-Type: application/json' -d '{
  "scenario_ids": ["<id-from-scenario-service>"],
  "environment_name": "mock",
  "label": "smoke"
}'
# -> {"run_id": "<uuid>", "status": "pending"}
```

Selector fields: `scenarios` (inline docs) | `scenario_ids` | `project_id` (every case in
a project) | `set_id`. Environment: `environment` (inline dict) or `environment_name`
(bundled/registry env; defaults to the bundled mock env when omitted). Optional:
`debug: true` + `breakpoints: [...]` (step-through; drive with
`POST /runs/{id}/debug/step|continue|pause|breakpoints`), `data_table`/`dataset`
(data-driven), `requires_topology: "<topology_id>"` — a gate that returns **424 Failed
Dependency** unless a run of that topology is live AND every participant is still bound
to its port.

`POST /flows/debug-run` is the sibling for test-firing one participant flow (inline
`flow` or `flow_id`, sample `request`, `debug` defaults to true); it lands in the same
run registry and uses the same debug controls.

### Watch — WebSocket with durable resume

```
ws://localhost:8100/runs/{run_id}/stream            (via portal: /api/orch/runs/{id}/stream)
```

Events are published to the backbone; with `REDIS_URL` set that is Redis Streams, so the
stream is durable and resumable: reconnect with `?last_event_id=<id>` (each frame carries
its `id`) and you receive everything after that entry — no gap after a disconnect.
Without Redis the backbone is in-memory (single process only).

### Fetch results

| What | Endpoint |
|---|---|
| Run history (newest first) | `GET /runs` |
| Full detail, per-step results | `GET /runs/{id}` |
| JUnit XML (CI import) | `GET /runs/{id}/junit` |
| Self-contained HTML report | `GET /runs/{id}/html` |
| Failure triage (taxonomy + fixes; adds a live doctor pass for connectivity-class failures) | `GET /runs/{id}/diagnose` |
| Diff vs previous like-for-like run (regressed/fixed steps) | `GET /runs/{id}/compare[?to=<base_id>]` |
| Trend / flaky scenarios | `GET /runs/trend`, `GET /runs/flakiness` |
| Certification / sign-off | `GET /runs/{id}/certification[/html]`, `POST /runs/{id}/certify`, `GET /signoffs`; certify needs `admin` or `operator` from a user (a service token still certifies); `POST /signoffs/{id}/approve` needs a user token with `admin` or `operator` (service, static and on-behalf-of tokens get 403; no MCP tool approves, since 2026-12-26) |

### Stop / cancel — cross-replica semantics

`POST /runs/{id}/cancel` tries, in order: (1) this replica owns the asyncio task →
cancel directly; (2) another replica owns it → route via the run-control channel
(Redis-backed when `REDIS_URL` set; every replica registers its in-flight runs and
listens for cancel requests); (3) already finished → returns its terminal status, not
a 404. So cancel is safe to send to any replica.

## 3. Load runs

### Start

`POST /load-runs`. Transaction selectors are the same as `/runs` (the first resolved
scenario is driven), plus profile fields:

```bash
curl -s -X POST localhost:8100/load-runs -H 'Content-Type: application/json' -d '{
  "scenario_ids": ["load-payment"],
  "environment_name": "mock",
  "type": "steady", "target_tps": 50, "duration_s": 60, "workers": 1
}'
```

Profile `type`: `steady` (target_tps) | `ramp` (start_tps→end_tps over ramp_s) |
`spike` (base_tps + spike_tps every spike_every_s for spike_duration_s) |
`soak` (connections + open_rate_per_s + heartbeat_interval_s). Extras: `mix` (weighted
transaction blend — supersedes scenario selectors; first entry is primary),
`provision_scenario_id`/`provision_scenario` (a scenario run ONCE before the load; if it
does not pass, the API returns **HTTP 424** `provisioning pre-run failed` and the load
never starts), `max_in_flight_per_worker` (backpressure cap, default 2000).

### Worker fleet vs in-process fallback

- In-memory bus (no `REDIS_URL`): workers run in-process immediately.
- Redis bus: shards are pushed to the bus for external `python -m worker.load_worker`
  processes. A provisioner (`PAYPROBE_WORKER_PROVISIONER`: `auto`|`local`|`docker`|
  `compose`|`none`; compose default `docker` with the socket mounted and image
  `payprobe-load-worker`) brings the fleet up automatically. If after a grace window
  nothing has claimed shards, the coordinator falls back to in-process workers — **unless**
  the demand exceeds the safe cap (`PAYPROBE_INPROC_MAX_TPS`, default 2000 peak TPS;
  `PAYPROBE_INPROC_MAX_CONNECTIONS`, default 5000 for soak), in which case it refuses,
  posts a `notice` on the run (visible on the Load page) and gives the manual command:

```bash
REDIS_URL=redis://<host>:6379 LOAD_RUN_ID=<run_id> python -m worker.load_worker
# or by container: LOAD_RUN_ID=<id> docker compose -f infra/docker/docker-compose.yml \
#   --profile load up -d --scale load-worker=4 load-worker
```

  Set `PAYPROBE_LOAD_EXTERNAL_WORKERS=1` to disable the in-process fallback entirely
  (real distributed fleets).

### Control and inspect

| Action | Endpoint |
|---|---|
| Live snapshot / final summary (`errors` split in `error_outcomes`: rejected / timeout / connection / other; `late_replies`; full accounting in `docs/operations/load-test-runbook.md` Step 4) | `GET /load-runs/{id}` |
| History (label `load:` prefix, headline metrics) | `GET /load-runs` |
| Stop (this replica → other replica via run control → stranded record reconciled to `interrupted`) | `POST /load-runs/{id}/stop` |
| Hot re-tune rate without restart (`target_tps`/`base_tps`/`spike_tps`/`end_tps`) | `POST /load-runs/{id}/retune` |
| Scale the fleet to N workers (dynamic path) | `POST /load-runs/{id}/scale` `{"desired": N}` |
| vs-previous regression diff (p95, error rate, TPS stability…) | `GET /load-runs/{id}/compare` |
| Fleet presence / drain one / drain all | `GET /load-workers`, `POST /load-workers/{wid}/stop`, `POST /load-workers/stop-all` |
| Provisioner capabilities + manual command template | `GET /load-workers/provisioner` |

## 4. Simulators, chaos, participant flows, network flows

### Simulators (in-process responders on the orchestrator)

- Ad-hoc: `POST /simulators` `{"label": "...", "config": {<TcpResponder config>}}` → id.
  List/detail/metrics: `GET /simulators`, `GET /simulators/{sid}`, `GET /simulators/{sid}/metrics`
  (stats + throughput timeline + last 50 decoded requests). `POST /simulators/{sid}/clear`
  resets counters. `DELETE /simulators/{sid}` stops it (a saved config of the same id survives).
- Saved: CRUD under `/simulator-configs`; `POST /simulator-configs/{cid}/start|stop`,
  `POST /simulator-configs/{cid}/enabled` — **enabled saved simulators auto-start on boot**
  (skip with `DISABLE_SIMULATOR_AUTOSTART=1`). Promote a running ad-hoc one with
  `POST /simulators/{sid}/save?enabled=true` (the live responder is re-keyed to the saved id).

### Chaos dial (live, no restart)

```bash
curl -s localhost:8100/simulators/<sid>/chaos                      # current dial + storm status
curl -s -X PUT localhost:8100/simulators/<sid>/chaos \
  -H 'Content-Type: application/json' -d '{"drop_pct": 20, "latency_ms": 300}'   # {} = off
curl -s -X POST localhost:8100/simulators/<sid>/chaos/storm -H 'Content-Type: application/json' \
  -d '{"phases":[{"duration_s":30,"chaos":{"drop_pct":100},"label":"outage"},
                 {"duration_s":30,"chaos":{},"label":"calm"}], "repeat":3}'
curl -s -X DELETE localhost:8100/simulators/<sid>/chaos/storm      # cancel + restore baseline
```

Accepted chaos keys: `seed, drop_pct, drop, latency_ms, malformed_pct, malformed,
malformed_mode, partial_pct, partial, partial_bytes`. A manual PUT cancels any running
storm; a storm restores the pre-storm baseline when it ends. Resilience certification
(chaos + load-run observation → graded certificate) lives at `GET|POST /resilience/runs`.

### Participant flows and network flows

- One flow: `POST /participants/start` `{"flow_id": "...", "port": <optional>}` — 409 if
  that flow is already running inside a live topology (would clash ports).
  `GET /participants`, `DELETE /participants/{pid}`. Per-transaction network traces:
  `GET /participants/traces`, `GET /participants/trace/{cid}`; capture pause/resume via
  `GET|POST /participants/capture`.
- Whole network (ADR-0004; the legacy `POST /topologies/{tid}/start` was removed —
  topologies migrated into network flows with the same ids):
  `POST /network-flows/{nid}/start`. Saved simulators referenced by `simulator` nodes
  come up first (and stop with the run only if the run started them). **Port planning
  happens before anything starts**: each flow's inbound connection port is the base (a
  participant node's `port` overrides it); N instances get base, base+1, … (no fixed
  port = ephemeral). A planned (host, port) wanted by two flows is a **409 port
  collision** and nothing is started; a mid-start failure rolls back the already-started
  participants + simulators. Start order = topological sort of the wiring edges (callees
  first; node list order when unwired). Every autostart `scenario` node (initiator) runs
  once the listeners are up (failure surfaced as `initiator_error`, not a teardown) and
  is cancelled on stop. `GET /topology-runs` shows health
  (`live/total/ready` — the same readiness the `requires_topology` run gate checks);
  `DELETE /topology-runs/{run_id}` stops the set.
- `GET /peers` — every established inbound socket on hosted listeners (simulators +
  participants) plus proxy upstream legs; per-run worker adapter sockets are NOT listed.

## 5. Schedules

`POST /schedules` with `{label, kind: "run"|"load", request: <CreateRunRequest or
LoadRunRequest body>, interval_sec | daily_at ("HH:MM" UTC), enabled}`. A 30s poll loop
triggers due schedules (disable loop: `DISABLE_SCHEDULER=1`). `kind: "load"` on an
interval with a soak profile = a **cyclic soak** (unattended leak-hunting).
`POST /schedules/{sid}/run` fires now; `POST /schedules/{sid}/enabled`, `DELETE /schedules/{sid}`.

Where scheduled runs land: the same registries as manual ones — `kind: "run"` in
`GET /runs`, `kind: "load"` in `GET /load-runs` (label = the schedule label; load runs
get the `load:` prefix). There is no separate schedule-run store.

## 6. Artifact and data conventions

Code defaults vs what the compose file actually sets — the difference is the #1 source
of "my X vanished after restart" reports:

| Store | Service | Code default | Compose setting | Volume |
|---|---|---|---|---|
| Run registry (runs + summaries, functional AND load) | orchestrator | `RUN_DB`; unset → `:memory:` when `PAYPROBE_ENV` ∈ {dev,development,test,local}, else `RUN_DB_PATH` (`/data/runs.db`) | `RUN_DB=/data/runs.db` (SQLite, WAL) | `orchestrator_data` |
| Saved simulators | orchestrator | `SIMULATORS_FILE` → `:memory:` | `/data/simulators.json` | `orchestrator_data` |
| Participant/topology desired state (re-launched on boot) | orchestrator | `ORCH_RUNTIME_FILE` → `:memory:` | `/data/runtime.json` | `orchestrator_data` |
| Schedules | orchestrator | `SCHEDULES_FILE` → `:memory:` | `/data/schedules.json` (since 2026-12-26, gotcha #1) | `orchestrator_data` |
| Sign-offs (immutable Go/No-Go snapshots) | orchestrator | `SIGNOFFS_FILE` → `:memory:` | `/data/signoffs.json` (since 2026-12-26, gotcha #1) | `orchestrator_data` |
| Scenarios/projects/sets | scenario-service | `DATABASE_URL` → `scenarios.db` (SQLite) | `/data/scenarios.db` | `scenario_data` |
| Config registries: catalog, formats, variables, tables, connections, flows, participant_flows, participant_groups, topologies (legacy migration input), network_flows, assist, test_data, environments | scenario-service | one JSON file each, sibling of the SQLite db (e.g. `/data/connections.json`); `:memory:` when db is `:memory:` | siblings in `/data` | `scenario_data` |
| Users/roles | auth-service | `AUTH_DB` | `/data/auth.db` (SQLite) | `auth_data` |
| Run event streams + load bus + run control | redis | in-memory backbone when `REDIS_URL` unset | `redis://redis:6379`, AOF-less RDB on volume | `redis_data` |
| Postgres schema (`users`, `environments`, `scenarios`…) | postgres | — | provisioned by `infra/postgres/init.sql` but **unused by default** (gotcha #3) | `postgres_data` |

Live simulator/participant *state* is always in-memory; the files above hold desired
state that is re-created on boot (enabled simulators auto-start; runtime.json re-launches
participants/network flows — skip with `DISABLE_PARTICIPANT_AUTOSTART=1`).

`GET /system` (orchestrator) reports `run_store_durable` and the rest of the posture, so
you can verify durability without shelling into the container.

## 7. Deploy / migrate (distilled from docs/history/MIGRATION-DEPLOY-RUNBOOK.md)

The pattern generalizes: pre-flight suites → rebuild only changed services → smoke-check
→ dry-run data steps → apply → verify → per-step rollback.

```bash
# 0. pre-flight (local)
make test-scenario && make test-orchestrator && make portal-build
# 1. rebuild + restart only the changed services
cd infra/docker
docker compose build scenario-service orchestrator portal
docker compose up -d  scenario-service orchestrator portal
# 2. smoke
curl -fsS localhost:8000/ready && curl -fsS localhost:8100/health
# 3. data migration — ALWAYS dry-run first (endpoints default to dry-run; ?apply=true applies)
curl -s localhost:8000/admin/migrate/collisions | jq .safe_to_flip   # GET, expect true. (Upstream bug: docs/history/MIGRATION-DEPLOY-RUNBOOK.md shows -XPOST here — the route is GET; POST returns 405.)
curl -s -XPOST localhost:8000/admin/migrate/seed-default-connections | jq '.create' # review
curl -s -XPOST 'localhost:8000/admin/migrate/seed-default-connections?apply=true' | jq '{created,failed}'
curl -s -XPOST localhost:8000/admin/migrate/slim-environments | jq '{remove,blocked}'  # optional; leave anything "blocked"
```

Applying (`?apply=true`) and any flag-default flip is a migration-class change — gate it
per `payprobe-change-control` (dry-run evidence + rollback path first).

Rollback is per-step and flag-based: `PAYPROBE_DEFAULT_CONNECTION_RESOLUTION=0` (undo
resolution), `PAYPROBE_CONNECTION_OVERRIDE_WINS=0` (legacy env-wins precedence), re-add
the slimmed env block, or delete the seeded default connection. In hardened deployments
add the bearer token to the `/admin/migrate/*` calls. Note (2026-07-03): the live
registry was verified a no-op for the connection/env part (`safe_to_flip: true`).

### Stuck-run reconcile (orchestrator crash/restart leaves runs "running")

A fresh orchestrator process owns no live load runs, so any DB row still `running` is an
orphan. Three ways it gets fixed — all end in status `interrupted` with a
`{"reconciled": true, "reason": ...}` summary:

1. Automatic on boot (startup hook).
2. `curl -s -XPOST localhost:8100/load-runs/reconcile` → `{"reconciled": [ids], "count": N}` —
   safe anytime; runs a live coordinator owns are skipped. Portal: Load page →
   "Fix stuck runs" button.
3. `POST /load-runs/{id}/stop` on a stranded run reconciles that one run.

## 8. Ops gotchas (each verified in code/compose)

1. **Schedules and sign-offs were in-memory in the compose files until 2026-12-26.**
   `SCHEDULES_FILE` and `SIGNOFFS_FILE` are now set to files on the `/data` volume in all
   four compose files (ADR-0021 phase 0). A stack deployed before that date keeps both in
   memory until it is redeployed, and what it held is lost on that restart.
2. **`PAYPROBE_ENV=dev` flips two behaviors at once**: it opens the auth gate AND makes
   an unset `RUN_DB` mean `:memory:`. Compose pins `RUN_DB=/data/runs.db` explicitly, so
   dev-mode compose still persists runs; a bare `uvicorn` dev process does not.
3. **Postgres runs but nothing uses it by default.** scenario-service is SQLite
   (`DATABASE_URL=/data/scenarios.db`); the compose comment says the Postgres store
   needs schema reconciliation with `infra/postgres/init.sql` before it can be used.
   Don't debug data issues in Postgres; look in the SQLite/JSON files on `scenario_data`.
4. **Redis is not published to the host** (no `ports:` mapping). A manual
   `python -m worker.load_worker` on the host cannot reach `redis://localhost:6379`
   unless you publish 6379 or run the worker inside the compose network
   (`--profile load` container path does this for you). A standalone load worker
   **exits immediately without `REDIS_URL`**.
5. **Load run refuses silently-looking?** If no external workers join and demand exceeds
   the in-proc cap, the run stays alive at 0 TPS with a `notice` explaining the fix —
   read `GET /load-runs/{id}` `.notice` before assuming a hang.
6. **Cancel/stop return values matter**: a stop on an already-finished run returns its
   terminal status (200), not 404. 404 means the id is genuinely unknown.
7. **`requires_topology` checks health, not existence**: every participant of a live run
   of that topology must still be bound to a port, otherwise the run start gets 424.
8. **The orchestrator needs the docker socket** for the default `docker` worker
   provisioner (`/var/run/docker.sock` mount + `PAYPROBE_WORKER_IMAGE`); remove the mount
   and dynamic fleet scaling degrades to the manual path (the API then returns the
   manual command instead of scaling).
9. **Event streams need Redis for resume.** Without `REDIS_URL` the backbone is
   in-memory: a portal reconnect after an orchestrator restart cannot replay missed
   events, and multi-replica setups won't see each other's streams at all.

## 9. Playground — ad-hoc execution by reference (ADR-0007)

One surface to fire a single interaction at anything addressable, without
authoring a scenario. Secrets resolve server-side (connection ⊕ override
matrix); echoes come back masked with the capture redaction rules. Backend
verified in code; the portal `/playground` page still owes a host build +
click-through.

```bash
# what can I call right now? (connections × envs, running sims, participants
# incl. NATS subjects, groups, crypto functions — each with sample chips)
curl -s localhost:8100/playground/targets | jq 'keys'

# fire one ISO 8583 message at a registered connection, resolved for an env
curl -s -X POST localhost:8100/playground/execute -H 'Content-Type: application/json' -d '{
  "target": {"kind": "connection", "id": "cn_to_auth", "environment": "mock"},
  "action": "send_message",
  "payload": {"mti": "0200", "amount": 1500},
  "message_format_id": null
}'
# target.kind: connection | group | simulator | participant | raw | function
# kind=raw takes host/port/adapter/protocol/config (parity with /hsm/command)

# history (per-user, in-memory ring, masked), re-fire, promote
curl -s localhost:8100/playground/history | jq '.rows[0]'
curl -s -X POST localhost:8100/playground/history/3/refire
curl -s -X POST localhost:8100/playground/save-as-scenario \
  -H 'Content-Type: application/json' -d '{"name": "explored-auth-flow"}'
curl -s -X DELETE localhost:8100/playground/history      # clear
```

Notes (verified in `orchestrator/api/main.py` + `api/playground.py`):

- Execution is fully delegated (`WorkerEngine._execute_step` / `run_crypto`)
  — no second engine. An unreachable target is a normal `{ok:false,error}`
  result, not a 5xx.
- Playground fires against a **running simulator** are tagged: `playground_hits`
  on the sim detail, and certification-time stats subtract in-window
  playground traffic — ad-hoc pokes don't contaminate a cert run.
- Assistant/MCP: `playground_targets` + `playground_execute` (toolkit tier
  **execute** — never journalled; refused in plan mode, hidden from advisor).
- `save-as-scenario` accepts `{"seqs": [...]}` to promote selected entries and
  `project_id` to file the result; default promotes the whole history. ISO 8583
  entries take the same replay options as a proxy capture (next section).

## Captured traffic as a replay baseline (ADR-0018, 2026-12-12)

```bash
# capture through a proxy (kind: "proxy", mode: "tap"), then:
curl -s -X POST localhost:8100/simulators/<sid>/capture/save-as-scenario \
  -H 'Content-Type: application/json' \
  -d '{"name": "auth-replay", "card_pool": "test-cards"}'
# -> {scenario_id, steps, unanswered, unmatched_responses, undecoded,
#     tokenized: ["2","7","11",...], dropped: ["52","64"], warnings: [...]}
```

- Options (also on `/playground/save-as-scenario` and the two MCP save tools):
  `card_pool`, `tokenize` (default true), `baseline` (default true),
  `ignore_fields` (default 7, 12, 13, 15, 37, 38, 54, 55, 64, 128).
- Pairing is per client connection by DE 11 (+ DE 41) and response class;
  a request without a response is counted in `unanswered` and not saved.
- Tokenized request: DE 2 / 14 / 35 -> `${card.*}`, DE 11 -> `${seq.stan(6)}`,
  DE 37 -> `${now.rrn}`, DE 7 / 12 / 13 -> `${now.fmt(...)}` (UTC). Dropped:
  34, 36, 45, 52, 53, 64, 128. DE 55 is sent as captured minus the card tags.
- Baseline: `mti`, `de_list`, an echo check `eq ${request.values.N}` for every
  field the host echoed, the recorded value for the rest outside the ignore
  set. A new build's run fails exactly the fields that changed.
- Without a card pool the save succeeds and warns; the run then fails with
  `card.*: card pool is empty`. Hosts that check DE 7/12/13 against a local
  clock need `${now.fmt(%m%d%H%M%S,<hours>)}` by hand.
- Cost: about 104 µs per step for a 30-field response (measured 2026-12-12,
  arm64 Mac); save a load copy with `"baseline": false`.
- The builder masks again whatever `capture.redact` says: DE 2 (BIN + last 4),
  14, 34, 35, 36, 45, 52, 53 and the DE 55 card tags. Private-use DEs (48,
  61 to 63, 120 to 127) are not masked; a dialect that carries card data there
  is not covered.
- A run binds one pool card for all steps: a capture with several cards warns,
  and card-dependent answers can fail as false regressions.
- Host-initiated requests (a host `0800`) and the client's answer are counted
  in `host_initiated` and not replayed.

## Database probes and run fixtures (ADR-0012, 2026-09-25)

- A `db_probe_core` / `db_probe_switch` connection is a real worker adapter now
  (PostgreSQL via asyncpg, SQLite via stdlib). Reads run in a read-only database
  session; the SQL for `query_transaction` / `query_balance` lives on the
  connection as `queries` (per-environment overrides for schema differences).
  How-to: `docs/adapters/db-probe.md`; example: `examples/scenarios/db_probe_settlement.json`
  against the bundled `example_sqlite_probe` connection.
- `GET /diagnostics?layers=databases` answers "why does my probe not work": per
  probe connection reachable / read-only enforced / writes enabled / named
  queries that do not parse. A dead probe BLOCKs (never fails) every scenario
  that touches it in phase 1.
- Writes: `writes: true` on the connection (per environment), every `execute`
  step declares a `cleanup` the runner executes at scenario end (any outcome,
  `cleanup` step outcomes in the run, `cleanup_failed:<step>` note never changes
  the verdict). `writes: "permanent"` allows `cleanup: null`.
- Load runs refuse a probe target with 400 unless the connection has
  `load_ok: true` (mocked probes exempt). The step must have a connection
  selected: a probe step still targeting its catalog type (`db_probe_core`) is
  refused under that name and the detail says so, since no saved connection's
  `load_ok` can apply to it (fix: pick the connection in the step, or put
  `load_ok: true` on the environment's inline adapter of that name). A mix
  run attaches selected connections exactly like a single run since
  2026-11-10 (target rewritten to the connection, `environment_overrides[<env>]`
  applied when the run names the environment); before, a mix step ran
  against its catalog type and the selected connection was ignored.
- Run fixtures (on by default; `PAYPROBE_RUN_FIXTURES=0` disables): `POST /runs {"fixtures": {"before": [...], "after": [...]}}`
  runs saved scenarios once around the run; results under `summary.fixtures`,
  in the sign-off report's Fixtures section and the provenance stamp. With the
  flag set to 0 the request is refused (400), never silently run without fixtures.

## Kafka (ADR-0015, 2026-12-02)

- PayProbe runs **no Kafka broker**. A `kafka` connection points at the
  operator's cluster (`bootstrap_servers` or host/port 9092, SASL PLAIN/SCRAM,
  TLS always verified). How-to: `docs/adapters/kafka.md`.
- Steps: `produce`, `request` (Spring `kafka_correlationId` / `kafka_replyTopic`
  headers), `consume` with `match` (expect-an-event). Simulator kind `kafka`
  (Simulators page "Kafka responder"); a flow whose trigger connection is Kafka
  runs as a consumer-group member.
- Network 409 "topic collision": two different flows consume one topic and
  either has no explicit `group_id`. Instances of one flow share
  `payprobe.flow.<flow_id>` and split partitions; more instances than
  partitions leaves the extras idle (Live Sessions shows no partition rows).
- New connection: portal `/connections/new/kafka` (direction, brokers +
  security with a required test, topics from the live list, save once; the
  old `/connections/kafka-wizard` redirects).
- Test connection and `GET /diagnostics?layers=kafka` are read-only and share
  `kafka_admin.verdict`: broker count, every named topic (`topic`, `topics`,
  `reply_topic`) exists; a missing topic with `create_topics` is a note / `warn`,
  never a creation. `POST /connections/test` with `list_topics: true` also
  returns the cluster's topic names (max 2000). Unreachable usually means the
  cluster advertises an address the orchestrator cannot reach.
- Admin: `GET /kafka/cluster|topics|groups`, `POST /kafka/topics`,
  `DELETE /kafka/topics/{name}`, all `?connection=<name>`; portal page `/kafka`;
  MCP `kafka_cluster`, `list_kafka_topics`, `create_kafka_topic`,
  `delete_kafka_topic`, `list_kafka_groups`. These act on the real cluster.
- Real-broker test: `KAFKA_TEST_BOOTSTRAP=localhost:19092` +
  `worker/tests/test_kafka_live.py` (container command in the guide).
- Avro (ADR-0016, 2026-12-03): `codec: "avro"` + `schema_registry: {url,
  auth}`. Read only: PayProbe never registers a schema and runs no registry.
  Produce uses `<topic>-value` latest (pins: `avro.value_subjects`,
  `avro.schema_ids`); consume decodes by the header id. Decimals are strings.
  "Subject ... not found" at connect / simulator start / Test: register the
  schema in the team's registry or pin a subject. A body
  `{"error": "not Avro: no magic byte ..."}` means the producer did not use the
  registry framing. An unknown codec name is a connect error (no JSON
  fallback any more, NATS included).

## Connection wizards (ADR-0017, 2026-12-03)

- Portal: Connections "+ New connection" opens a type picker; guided setup at
  `/connections/new/iso8583|payshield|nats|kafka`; REST, gRPC, DB probe open
  the full editor. Guide: `docs/adapters/connection-wizards.md`.
- `POST /connections/claim-check` (orchestrator), body `{"config": {...,
  "mode": "inbound"}}`: read-only check of a listener's port (bind host local,
  held by a running participant / simulator, fleet advertisement = warn,
  loopback connect accepted = something else holds it, only a warn while
  fleet hosting is live) or a NATS
  subscriber's subjects against running NATS responders (same subject, same
  server, no queue group on either side = error, the planner's 409; mixed
  groups = warn). Never binds, subscribes or raises; sees running pieces only.
- `POST /connections/test` on a `payshield` connection now returns `health`
  (`error_code`, `lmk_check`, `firmware`) and `detail` "LMK check … · firmware
  …" when NC answered `00`.
- A wizard's "save without a passing test" (outbound) or "save anyway" over a
  failed claim check (inbound) stores nothing extra: the saved connection
  does not know it was untested.

## Message format export / import (2026-12-11)

Moves custom Message Formats between installations as one JSON file. All
three endpoints are on scenario-service (:8000, `/api/scenarios/` behind nginx)
and need the same auth as the other `/formats` calls.

| Call | Does |
|---|---|
| `GET /formats/export` | Every custom format in one file, `message-formats.json`. Built-ins are left out. |
| `GET /formats/{id}/export` | One custom format. A built-in id is a 400 (clone it, export the clone). |
| `POST /formats/import?on_conflict=fail\|replace\|skip` | Raw JSON body. Creates the formats of the file, all or nothing. |

- File shape: `{"kind": "payprobe.message-formats", "version": 1, "formats":
  [{id, protocol, name, version, group, description, definition}],
  "keys_omitted": [ids]}`. Import also reads one bare format object. A file
  with a `version` above 1 is a 422. YAML is not read.
- **Ids are kept.** Connections, simulators and steps refer to a format by id
  (`format_id`, `message_format_id`), so an imported format answers to the same
  references. An entry without an `id` gets one from its name and version.
- **Conflicts.** An id that already exists is a 409 that lists the conflicts
  and writes nothing (`on_conflict=fail`, the default). `replace` overwrites
  the stored format. `skip` keeps the stored format and creates the rest. A
  built-in id is never written: it is a conflict under `fail` and skipped
  under `replace` and `skip`.
- **Validation.** Every entry passes the same checks as `POST /formats`
  before anything is written. One bad entry is a 422 naming `formats[i]` and
  its name, and the registry file is not touched.
- **Key material.** A secret-named value held as clear text (`mac.key` as hex)
  is left out of the file, and the format id is listed in `keys_omitted`. A
  `${key.NAME}` reference is kept. Import reports `keys_missing`: written
  formats the file lists in `keys_omitted`, and any format with a `mac` block
  and no key. A simulator or connection bound to a format whose `mac` block
  has no key does not start: the ISO 8583 client adapter and the TCP responder
  both refuse it at construction with `mac.key is required`. Set the key with
  `PUT /formats/{id}`.
- Response of import: `{"created": [ids], "replaced": [ids], "skipped": [ids],
  "keys_missing": [ids]}`.
- Portal: Message Formats page, **Import** and **Export all** in the header,
  **Export** on an open custom format (disabled while it has unsaved edits).
  **Export all** writes saved versions and says so when the open format has
  unsaved edits. The result of an export or import stays in a banner on the
  page until dismissed.
  A 409 asks "Replace", then "Import new only". MCP: `export_formats`,
  `import_formats`.
- Not covered: the test keys a `${key.NAME}` reference names travel
  separately (Test data, keys). The request size is bounded by the proxy
  (nginx default 1 MB, no `client_max_body_size` is set under `infra/nginx`;
  an export of the built-in 1987 table measured 9,524 bytes).
- Known gap, older than this feature: `GET /formats` and `formats.json` hold
  an inline `mac.key` in clear text. Only the export file drops it. Use a
  `${key.NAME}` reference.

## Service registry (ADR-0022, phases 1 to 6, 2026-12-29)

- What it is: who each system under test is (owner, tier, lifecycle, what it
  depends on). Portal: **Services**, top level, `/services` and
  `/services/<name>`. Guide: `docs/services.md`; the page has its own guide.
- A fresh installation has no service. Nothing seeds one.
- Store: `services.json` beside the scenario database (`/data/services.json`
  in compose; `SERVICES` overrides the path). `"format": 1`. A newer format
  or invalid JSON stops scenario-service at start and the file is left as it
  is.
- Membership is one field on the connection: `PUT /connections/{name}` with
  `"service": "<name>"`. Unknown name = 400, bad shape = 422. `""` or no
  field = no service. `GET /connections?service=<name|none>` filters.
- `GET /services` (filters `owner`, `tier`, `lifecycle`, `tag`, `q`) returns
  `{services, total, unassigned_connections, owners, tags}`;
  `GET /services/{name}` adds `interfaces` (address per environment, never a
  secret), `scenarios` (`via`: `direct` or `call`), `depends_on_services`,
  `used_by`. `POST` 201 / 409, `PUT`, `DELETE` 204.
- `DELETE /services/{name}` answers 409 while a connection names it or a
  service depends on it; `detail.connections` and `detail.services` list
  them. Clear those first. There is no cascade and no rename.
- "Scenarios 0" on a service with connections: the steps reach those
  connections in no way the run would. Check that the step picks the
  connection or a group, or that the connection is the default of its type.
  An `http` node with a typed URL never counts.
- The scenario list is a forecast (default flags, no inline environment
  adapters). The record is the run stamp: `GET /runs/{id}` on the
  orchestrator returns `services`, `{service: {scenario_ids, build,
  source, set_by, set_at}}`, read from the wired run. The four build keys
  are the build declared for the run's environment when the run started,
  `null` when none was declared. `{}` = the run reached no registered
  service, the registry was unreachable at run build, or the run is older
  than the stamp. Security runs and load runs are not stamped.
- Run a service: `POST /runs` with `{"service": "<name>",
  "environment_name": "<env>"}`. 400 with another selector (`scenarios`,
  `scenario_ids`, `project_id`, `set_id`) or when no scenario covers it,
  404 for an unknown name, 502 when the registry cannot be read. It never
  falls back to another selection. Works in `POST /schedules` (resolved at
  each firing), in MCP `run_scenario(service=...)` and in a workflow `run`
  node. Portal: the **Run all** control on the service detail.
- Run a service with everything that depends on it: add
  `"with_dependents": true`. The set is `GET /services/{name}/impact`
  (scenario-service): the dependents over `depends_on`, 5 levels at most,
  and every scenario that covers one of them. 400 without `service`. 502
  when scenario-service has no impact route: the run is not started and
  never falls back to the service alone. The answer of `POST /runs`
  echoes `with_dependents`; no echo = the orchestrator is older than
  phase 5 and ran the service alone. Portal: **Run with dependents** in
  the block "If this service changes".
- Declare a build: `PUT /services/{name}/builds/{environment}` on
  scenario-service with `{"version": "4.2.0", "source": "pipeline 811"}`.
  400 for an environment that is not registered or a 51st environment,
  404 for an unknown service, 422 for an empty or too long value or a
  source URL with a credential. The same value again writes nothing.
  `DELETE` on the same path clears it. This is the call a deploy pipeline
  makes; the Builds panel shows it filled in. Nothing verifies the value.
- "The chip is dashed" / "Not tested yet": a build is declared for that
  environment and the last run there judged another build or none. Start
  a run against the environment. A build declared while a run is going is
  not in that run's stamp.
- "The sign-off shows no build": the build was declared after the run
  started, the run carried an inline environment, or the registry did not
  answer when the run started (one WARNING "stamped without a build" in
  the orchestrator log). A sign-off reads the stamp, never the registry.
  `system_under_test` is filled only when the run covered exactly one
  service and it had a build.
- "The builds are gone after an edit": the registry is older than phase 5
  (a downgrade). That version rewrites the service from the form and
  drops `builds`. Declare them again after the upgrade.
- New service: the portal opens a four-step wizard at
  `/services/new/wizard`. Nothing is written before **Create the
  service**; it then writes the service, the membership of each picked
  connection and each build, and lists each write. "Created, with writes
  that failed": the service exists; press **Try the rest again**, or
  finish on the service page (Assign connections, Builds).
- Many services at once: `POST /services/import` on scenario-service, the
  body is the file `{"kind": "payprobe.services", "version": 1,
  "services": [{name, title, owner, ...}]}` (the body of `POST /services`
  per entry, 500 entries, 1 MiB). **A dry run unless `?apply=true`**: the
  answer lists every entry with `action` (`create`, `unchanged`,
  `conflict`, `skip`, `replace`, `invalid`). `?on_conflict=fail|skip|replace`
  decides a name registered with other fields. One `conflict` or `invalid`
  entry blocks the file: 409 or 422 with the list, nothing written.
  Portal: **Services → Import** (`/services/new/import`, three steps).
- The registry as a file: `GET /export/services` (portal: **Export**).
  No builds, no connections. Export, edit, import with
  `on_conflict=replace` is the bulk edit.
- "The import says applied false": the call had no `apply=true` (a dry
  run), or an entry blocked it; read `counts` and the entries with
  `problems`.
- "Tags and links are gone after an import with replace": the file left
  them out. A replace saves the file's fields; a missing one goes back to
  its default. Builds and connections are kept. Export first, edit the
  export.
- "405 on `/services/import`" or "404 on `/export/services`": the registry
  is older than phase 6.
- "Imported services have no interface": a file does not assign
  connections (ADR-0022 item 43). Use **Assign connections**.
- Status board: `GET /services/status?service=&environment=` on the
  orchestrator, rows `{service, environment, run_id, verdict, finished_at,
  build}`; `build` is what that run judged, read from its stamp.
  Verdict = the worst of the run's scenarios that reached the service:
  `failed` > `error` > `blocked` > `passed`.
- "No chip for my run": the run must name an environment
  (`environment_name`, no inline `environment`), reach a connection of the
  service, and be none of cancelled, debug, security, load. A service
  covered only `via call` gets no row while `PAYPROBE_WIRE_SUB_SCENARIOS`
  is off (the default): the run then does not wire sub-scenario steps to
  the connection they pick. The orchestrator log names those steps in one
  WARNING ("step(s) of call sub-scenarios keep their catalog target").
  Set the variable to `1` on the orchestrator and start it again; read
  "Sub-scenarios: when a `call` node counts" in `docs/services.md` first,
  because it changes where those steps dial.
- "Chips missing on the whole page": the board comes from the orchestrator;
  the page says so under the list head. An orchestrator older than phase 2
  answers 404 there, and the page keeps Run off.
- Update order: orchestrator before the portal, the MCP server and
  agent-hub. An orchestrator from before phase 2 **ignores** `service` on
  `POST /runs` and runs the bundled examples against the named environment.
  Before a downgrade remove `service` from schedules and workflow `run`
  nodes. The run database needs no step by hand in either direction.
- A stale chip: rows are keyed by service and environment name and are
  never removed. A deleted environment, or a service registered again under
  an old name, keeps the old row until a new run replaces it. The table is
  `service_status` in the run database (`RUN_DB`).
- `GET /connections/{name}/usage` (scenario-service): the scenarios that
  reach a connection and how (`pick`, `group`, `default`). The assistant's
  and the agents' `delete_connection` and the MCP tool `delete_connection`
  refuse while it lists any, and when it cannot be read (the MCP tool since
  2026-12-30: a failed tool call that says "nothing was deleted", no
  argument skips it). The Connections page shows the list before a delete
  and before a rename and lets the person decide. `DELETE
  /connections/{name}` itself asks nothing, by decision: the journal revert
  deletes through it (ADR-0022 item 24, Decisions 62 to 64).
- Models read services with `list_services` and `get_service` (assistant,
  agents, MCP); `get_service` adds the board rows as `status` and shows
  `builds`. No tool writes a service or declares a build. A tool that saves a connection can set `service`; the
  store refuses an unknown name.
- **Requests (phase 3, the collection).** A request is a scenario with
  exactly one step, an action step; there is no request record.
  `GET /services` counts them as `requests` (they are also in `scenarios`);
  a row of `scenarios` in `GET /services/{name}` carries `request`, and
  when true `target`, `action`, `checks`. Portal: the Requests section of
  the service detail, `/services/<name>?request=<id>` or
  `?request=new&connection=<name>`.
- `GET /connections/{name}/actions` (scenario-service): what a request on
  the connection can pick, `{connection, type, mode, service, actions}`.
  The connection's own named actions (`http`) and queries (`db_probe`)
  first, then the step catalog of its type. Names and shapes only. An empty
  list (`grpc`, `mcp`) means the action is typed.
- Send one request: `POST /playground/send-step` (orchestrator) with
  `{scenario, step_id, environment_name}`; the scenario is the draft, saved
  or not. Built like a run (connection by pick, group or type default under
  that environment, variables, test data, format), run by the run's step
  runner. **No run record, no stamp, no board row.** A `mode: mock`
  environment answers from the mock adapter (`"mode": "mock"` in the
  answer); `GET /environments` lists `mode`. The echo is redacted. A real
  send to a registered connection lands in the caller's Playground history.
- "Send answers 400": no `environment_name`; the step is not an action or
  has no target or action; an attack option; or a `${...}` that only a run
  knows (the detail names it, nothing was dialled). 404: `step_id` not in
  the draft. "Send is not there" on the page: the orchestrator is older
  than phase 3 (404 on the route); use Run.
- "The request passed but the chip did not change": by design, Send files
  nothing. **Run all** on the service runs requests and scenarios together
  and files the row.
- No tool sends a request (`mcp-server/tests/test_no_send_step_tool.py`).
- **Contracts (phase 4, OpenAPI only).** A contract is the OpenAPI 3 file of
  an `http` connection: `PUT /connections/{name}/contract` (the body is the
  file, JSON or YAML, `?file_name=`), `GET` and `DELETE` on the same path,
  `GET /contracts` for all. Store: `contracts.json` beside `services.json`
  (`CONTRACTS` overrides the path), `"format": 1`, same start rules. Portal:
  the Contract control on an `http` connection of a service,
  `/services/<name>?contract=<connection>`.
- A contract is a reference only. A run and Send read the connection's
  `actions`, never the contract. Deleting or replacing it breaks no request.
- Add operations to the collection:
  `POST /connections/{name}/contract/requests` with `{"operations": [ids]}`
  or `{"all": true}` (optional `project_id`). An id is the method and the
  path as written, `GET /orders/{orderId}`. It writes the missing named
  action on the connection and saves a one-step scenario; a second call
  changes nothing; 200 requests a call, `remaining` says what is left.
- "Upload answers 400": Swagger 2 (convert it), no `openapi` or `paths`,
  invalid JSON or YAML, more than 2,000 operations, or the connection is
  not `http`. "413": above 2 MiB. A 413 with an HTML body at about 1 MB is
  nginx from before the update: its file needs `client_max_body_size 3m`
  on `/api/scenarios/` and a reload.
- "An operation shows Not called though a step calls it": the step must
  reach this connection (pick, group or type default) and its action must
  resolve to the operation's method and path. An `http` node with a typed
  URL, a step inside a `call` sub-scenario and an action that only an
  environment override defines are not counted.
- "N steps name an action this connection does not hold" (red block on the
  contract panel, `lost_actions` in the contract view): the connection was
  saved from an editor opened before the Add and its older `actions` came
  back. Until repaired, a run or Send sends those requests to the base URL
  (`POST /` with the payload, `GET /` without). Press **Write the actions
  again**, or `POST .../contract/requests` with the operations; no second
  request is created.
- "The query parameter is not sent" or "the path parameter is in the body":
  the worker is older than phase 4 and ignores the action keys `query` and
  `body_omit`. Update the workers and the orchestrator first.
- A deleted connection leaves its contract: `GET /contracts` shows
  `"orphan": true`; `DELETE /connections/{name}/contract` removes it.
- The echoed request of an `http` step carries `query`, the query
  parameters sent, redacted by parameter name. The HTTP client's log line
  has the query of its URL redacted the same way
  (`redact.redact_log_text`); a secret written into the path itself is
  not masked there, only card numbers are.
- No tool uploads or deletes a contract or adds its operations
  (`mcp-server/tests/test_no_contract_tool.py`). `get_service` shows the
  counts per interface.

## Provenance and maintenance

Verified 2026-07-03 against the working tree (compose file, nginx conf,
`packages/orchestrator/api/{main,load_coordinator,run_store,worker_provisioner}.py`,
`packages/scenario-service/api/main.py`, `packages/auth-service/api/main.py`,
`docs/history/MIGRATION-DEPLOY-RUNBOOK.md`, `docs/operations/load-test-runbook.md`,
`infra/postgres/init.sql`, portal Load page). Re-verify before trusting:

```bash
# service list, ports, profiles, volumes, env defaults
sed -n '1,60p' infra/docker/docker-compose.yml && grep -n 'ports:\|profiles:\|_FILE\|RUN_DB' infra/docker/docker-compose.yml
# orchestrator endpoint inventory (the tables above)
grep -n '@app\.\(get\|post\|put\|delete\|websocket\)' packages/orchestrator/api/main.py
# storage defaults (":memory:" fallbacks)
grep -n 'RUN_DB\|SCHEDULES_FILE\|SIMULATORS_FILE\|SIGNOFFS_FILE\|ORCH_RUNTIME_FILE' packages/orchestrator/api/main.py
grep -n '_sibling_file\|DATABASE_URL' packages/scenario-service/api/main.py
# in-proc caps + fallback + manual worker command
grep -n 'inproc_max\|manual_command\|LOAD_EXTERNAL' packages/orchestrator/api/{main,load_coordinator,worker_provisioner}.py
# migration steps
sed -n '1,100p' docs/history/MIGRATION-DEPLOY-RUNBOOK.md
# nginx proxy routes
grep -n 'location\|proxy_pass' infra/nginx/nginx.dev.conf
```

Volatile facts most likely to drift: compose env defaults (worker provisioner backend,
port vars), the in-proc caps (2000 TPS / 5000 conns), and Postgres-store readiness
in scenario-service.
