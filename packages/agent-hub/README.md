# agent-hub — agent registry (ADR-0010, phase 1)

Registry of **agent principals** and **workflow definitions** for PayProbe.
An agent definition is an identity: role, instructions, a tool allowlist drawn
from the one toolkit registry (`payprobe_common.agent_toolkit`), a mode
(`advisor` | `plan` | `full`, default `plan`), a write scope, per-heartbeat
limits, a schedulability budget, triggers and RBAC. A workflow is a JSON DAG of
`agent_task` / `tool` / `condition` / `approval` / `parallel` / `join` / `run`
nodes, with optional `triggers` (event, schedule) of its own (ADR-0020).

`GET /agents` and `GET /workflows` list definitions with the facts a card
shows, read from the active spec, or from the latest version while nothing is
published (`spec_from`): `role`, `mode`, `triggers`, and `tools` (agents) or
`nodes` (workflows, id and type). `latest_status` is `draft` while a version
newer than the active one waits to be published. Instructions and request
bodies are never in the list.

Published versions are immutable (provenance hash `spec_sha256`), one version
is active per definition, pinned references (`name@N`) survive newer
publishes, builtins cannot be retired. Validation happens at publish time and
lives in machinery, not prompts: unknown tools, read-only `advisor` agents
holding write tools, mode escalation in workflows, a write or execute `tool`
node without an `approval` ancestor (an `environment` label does not exempt
it), a `condition` outside the expression subset or reading a node that does
not exist, `full` mode outside `mock`
without an `approval` ancestor, and reviewer == executor are all refused.

State is **PostgreSQL only** (the platform database, tables prefixed
`agent_hub_`, numbered idempotent migrations applied at startup). There is no
file fallback; a missing DSN fails startup.

## Activity lists

`GET /heartbeats` and `GET /runs` list newest first. With no filter they read
the `started_at` indexes of migration 6 (`agent_hub_heartbeats_started`,
`agent_hub_runs_started`) instead of sorting the table. A filter that is set
is a real predicate in the statement; one that is not set is absent from it.

Measured 2026-12-26 on a local PostgreSQL 15, 20 000 synthetic rows per
table, through the store (median of 30 calls):

| Call | Before | After | Changed by |
|---|---|---|---|
| newest 100 heartbeats, no filter | 14.7 ms | 2.1 ms | the index |
| newest 100 runs, no filter | 7.1 ms | 1.9 ms | the index |
| heartbeats by `subject`, on a connection that served the unfiltered list first | 3.5 ms | 0.8 ms | the statement |

Known cost: on a plan the connection has cached, a lookup for a rare agent,
a rare workflow or a rare status (`waiting`) walks the `started_at` index and
filters, because that plan is built for an average value. Measured with the
generic plan forced, same data: 1.4 to 1.7 ms, against 2.1 to 2.2 ms before
this change (a sort of the whole table) and 0.05 ms on a first execution.
It grows with the table. `GET /approvals` and `GET /plans` keep the older
statement shape; their tables hold one row per gate or plan.

Migration 6 builds both indexes inside its transaction at startup (21 ms at
that size); writes to the two tables wait for it. Rollback is `DROP INDEX`
on the two names.

`GET /catalog` reads `node_types` from the model's `NodeType`.

## Run

```sh
AGENT_HUB_DATABASE_URL=postgresql://payprobe:payprobe@localhost:5432/payprobe \
AUTH_JWT_SECRET=... uvicorn agent_hub.main:app --port 8600
```

| Env | Meaning |
|---|---|
| `AGENT_HUB_DATABASE_URL` (or `DATABASE_URL`) | Postgres DSN, required |
| `AGENT_HUB_POOL_MAX` | pool size (default 5) |
| `AGENT_HUB_SEED` | `0` disables seeding the five builtins on first start |
| `AGENT_HUB_ADMIN_ROLES` | roles that may create/publish/pause (default `admin`) |
| `AGENT_HUB_MODEL_ALLOWLIST` | optional comma list restricting `spec.model` |
| `AGENT_HUB_ALERT_WEBHOOK_URL` | D11 alert webhook: POSTed on `failed` / `budget_exceeded` / `timed_out` heartbeats and on advisor findings at `warn` or above; unset = disabled |
| `AGENT_HUB_ALERT_WEBHOOK_SECRET` | signs each POST as `X-PayProbe-Signature: t=<ts>,v1=<HMAC-SHA256("<ts>.<body>")>` (the Stripe scheme); unset = unsigned |
| `AGENT_HUB_ALERT_TIMEOUT_S` | per-attempt timeout (default 5; 3 attempts, backoff 1 s then 4 s) |
| `AGENT_HUB_ENGINE_TICK_S` | housekeeping interval (default 30): expires timed-out approvals, wakes due `schedule` triggers |
| `AGENT_HUB_SCHEDULER` | `0` turns the schedule ticker off (events via `POST /events` still wake agents) |
| `AGENT_HUB_WEBHOOK_SECRET` | HMAC secret for inbound `/webhooks/events/{event}` and `/webhooks/agents/{name}` (signature `X-PayProbe-Signature: t=<ts>,v1=<HMAC-SHA256("<ts>.<body>")>`); unset = those routes answer 503 |
| `AGENT_HUB_EGRESS_ALLOW` | extra LLM hosts a prompt may be sent to (comma list; exact host, `*.suffix`, optional `:port`; may be http). Always allowed over https: `api.openai.com`, `api.anthropic.com`, and the host of `ASSIST_LLM_BASE_URL`. Anything else fails the heartbeat with `egress refused` before a byte leaves; `/health.egress` lists the effective set |

Subjects: every heartbeat may carry a `subject` (`run:<run id>` when the wake
input is a JSON object with `run_id`, which event payloads and triage wakes
are; `wfrun:<id>` for workflow agent tasks; or an explicit `subject` on the
wake body). `GET /heartbeats?subject=run:<id>` is how the portal's run report
attaches the agents' verdicts to a run: shown as advisory, never consulted by
the gates.

Workflow runs (phase 3): `POST /workflows/{name}/run` (inputs, optional
`version`), `GET /runs[?workflow=&status=]`, `GET /runs/{id}`,
`POST /runs/{id}/cancel`, `GET /approvals[?status=pending|all]` (the inbox),
`POST /approvals/{id}/decide` (`approved` / `rejected` + note, needs one of
the node's roles or admin), `GET /plans[?run=]`. A run's `node_states` and
`results` are the whole state; a restart resumes every active run from them.

Run nodes and workflow triggers (ADR-0020): a `run` node (`kind`
`scenario_run` or `load_run`, a `request` of registry ids and one
`environment_name`, `timeout_s` default 3600) is executed by the engine, never
by a model, and only below an approval's `approved` edge on every path (no
`mock` exemption). The request is rendered when the gate is requested, shown
in the approval's `context.runs`, and sent unchanged. The node is `starting`,
then `running` with `platform_run: {kind, id}`, polled every 5 s; it ends
`done` with `{kind, run_id, status, passed, environment, label, summary}`
(a red run is a result), or `failed` on a refused start, a 404, or the
timeout, which also stops the platform run. Cancelling the workflow run stops
only the platform runs it started (`agent_hub_platform_runs`, migration 5). A
node found `starting` after a restart is failed and never replayed. A
workflow's `triggers` start it from `POST /events`, the signed
`/webhooks/events/{event}` and the 30 s tick, under a role-less principal;
below an approved gate its nodes act as the approver. A start is skipped
(`paused`, `duplicate`, `max_active`, `own_run`) and the skip is returned
under `workflows` by `/events` and counted in `/health.wakes`.

Folded-in assistant (ADR-0010 D2): the former :8400 service is mounted under
`/assistant` (`/assistant/agent/chat`, `/assistant/agent/chats`, ...), with
its own gate and stores (`REDIS_URL` for sessions and history, memory when
unset). `/assistant/health` is public and answered by agent-hub. The
`assistant` compose service is a deprecated alias for one release.

Wake sources (phase 4): `POST /events` (`{"event": "run.failed", "subject":
{...}}`, platform service token or admin) wakes every active agent with a
matching `event` trigger, one heartbeat each with the event as input; the
orchestrator emits `run.completed`, `run.failed` and `gate.failed` when
`AGENT_HUB_API_URL` is set. `schedule` triggers (`interval_sec`, `daily_at`
UTC) are woken by agent-hub's own tick, never while agents are paused.

Inbound webhooks (for systems without a PayProbe token): sign the raw body
with `AGENT_HUB_WEBHOOK_SECRET` (`t=<unix ts>,v1=<hex HMAC-SHA256 of
"<ts>.<body>">`, 5 min tolerance) and POST it to
`/webhooks/events/{event}` (JSON object; wakes agents with that `event`
trigger) or `/webhooks/agents/{name}` (any text, becomes the wake input; the
agent must declare `{"kind": "webhook"}` in its triggers, else 409).
| `PAYPROBE_ENV`, `API_TOKEN`, `AUTH_JWT_SECRET` / `AUTH_JWT_PUBLIC_KEY` | the platform auth gate (fails closed outside dev) |

## Test

```sh
cd packages && PYTHONPATH=. pytest agent-hub/tests -q       # or: make test-agent-hub
```

Needs a reachable Postgres at `AGENT_HUB_TEST_DATABASE_URL` (default: the
compose dev credentials on localhost, database **`payprobe_test`**, created on
demand); without one the suite skips with a reason rather than silently
passing against a file. The suite truncates every agent-hub table before each
test, so never point it at a database holding a real registry: the old default
(the platform's `payprobe` database) erased a day of heartbeat history on
2026-09-23. Compose does not publish 5432; forward it first (a `socat`
sidecar on the compose network, or a compose override).
