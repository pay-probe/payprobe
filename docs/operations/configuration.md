# Configuration reference

> **Reference** — every environment variable the PayProbe services read, what it
> does, and its default. Set these at deploy time (compose `environment:`, k8s
> env, or your secret manager). The portal's **Settings → System** panel shows
> the resulting posture read-only, so you can confirm a deployment matches this
> table without shelling in.

Conventions: defaults in **bold** are what you get when the variable is unset.
"Dev" means `PAYPROBE_ENV` is one of `dev`, `development`, `test`, `local`.

## Environment mode

| Variable | Default | Effect |
|---|---|---|
| `PAYPROBE_ENV` | **unset** (treated as prod) | `dev`/`test`/etc. relaxes fail-closed behaviour (auth gate, durable storage, code gating). Anything else (or unset) is treated as production: secure-by-default. |

## Authentication

Set the same `AUTH_JWT_SECRET` on the auth-service (which signs) and on every
verifier (orchestrator, scenario-service) so tokens validate locally.

| Variable | Service(s) | Default | Effect |
|---|---|---|---|
| `AUTH_JWT_SECRET` | auth, orchestrator, scenario | — (required in prod) | HS256 signing/verification secret. |
| `AUTH_JWT_PUBLIC_KEY` | orchestrator | — | RS256 public key (PEM) — alternative to the shared secret. |
| `API_TOKEN` | orchestrator, scenario | — | Optional static bearer accepted alongside JWTs (service-to-service). |
| `AUTH_TOKEN_TTL_SEC` | auth | **3600** | Access-token lifetime (seconds). |
| `AUTH_JWT_ISSUER` | auth | **payprobe-auth** | `iss` claim written + checked. |
| `AUTH_ADMIN_USER` | auth | **admin** | Bootstrap admin username (first start only). |
| `AUTH_ADMIN_PASSWORD` | auth | dev: **admin**; prod: unset ⇒ no seed user | Bootstrap admin password. |
| `AUTH_DB` | auth | **/data/auth.db** | SQLite path for the user store. |

The gate **fails closed**: outside dev, a request with no valid credential gets
401, and if *no* auth is configured at all the service returns 503 rather than
serving openly.

## Code-node sandbox

`code` nodes run user Python/JS. See [Code step](../scenarios/code-step.md).

| Variable | Default | Effect |
|---|---|---|
| `PAYPROBE_CODE_SANDBOX` | **auto** | `auto`: network-isolate (Linux netns) when the kernel allows, run without it otherwise. `strict`: require isolation — refuse to run if unavailable (use for untrusted authors). `off`: no isolation (trusted authors only). |
| `PAYPROBE_ALLOW_UNAUTH_CODE` | **unset** | When auth is off *and* no sandbox is active, `/nodes/execute` refuses code nodes. Set to `1` to allow them anyway (trusted local dev only). |

A network namespace blocks egress (SSRF/exfiltration) but does **not** isolate
filesystem reads — run under nsjail/gVisor for fully untrusted multi-tenant code.

## Run state & scaling

| Variable | Default | Effect |
|---|---|---|
| `RUN_DB` | dev: `:memory:`; prod: **/data/runs.db** | Run-registry SQLite path. Persist on a volume so restarts/replicas keep history. WAL mode is enabled for file DBs. |
| `RUN_DB_PATH` | **/data/runs.db** | Default file used in prod when `RUN_DB` is unset. |
| `SIGNOFFS_FILE` | `:memory:`; compose: **/data/signoffs.json** | Go/No-Go sign-off snapshots and baselines (ADR-0003). The compose files set it since 2026-12-26; before that a sign-off was lost when the container was recreated. |
| `SCHEDULES_FILE` | `:memory:`; compose: **/data/schedules.json** | Scheduled runs. Set by the compose files since 2026-12-26, for the same reason. |
| `REDIS_URL` | — | Enables the Redis event backbone, load bus, and cross-replica run control (observe/cancel/stop any run from any replica). Without it the orchestrator is single-node. |
| `SCENARIO_API_URL` | **http://scenario-service:8000** | Where the orchestrator fetches scenarios. |
| `AUTH_API_URL` | **http://auth-service:8300** | Used by the `/status` aggregator. |
| `PAYPROBE_LOAD_EXTERNAL_WORKERS` | — | `1` disables in-process load-worker fallback (true distributed fleet only). |
| `DISABLE_SCHEDULER` | — | `1` turns off the scheduled-run loop. |
| `PAYPROBE_RUN_FIXTURES` | **1** | ADR-0012. On: `POST /runs` accepts `fixtures: {before: [scenario ids], after: [scenario ids]}`; `before` fixtures run once after phase 1 (a failure BLOCKs every scenario and fails the run), `after` fixtures run once after phase 3 in a `finally` (also on cancel) and never change the verdict; outcomes land under `summary.fixtures`, the sign-off report and provenance, never in gate percentages. `0` is the escape hatch: a request naming fixtures is refused with 400 (never silently run without them). |
| `PAYPROBE_ISO8583_FORMAT_ENCODING` | **1** | ADR-0011. On: a simulator bound to a Message Format also takes the format's wire `encoding` profile (`ascii`, `binary`, or an axis dict: binary bitmap / BCD / EBCDIC / raw binary / BCD or binary length indicators), so a dialect declared binary really binds binary; a legacy `framing.encoding` text codec is dropped from the config, and a format whose encoding disagrees with the config's own is refused with a 400. `0` is the escape hatch: only the DE table and presence matrix bind (pre-ADR posture) and the disagreement is logged, not refused. |
| `PAYPROBE_WIRE_SUB_SCENARIOS` | **0** | ADR-0022 item 23. On (`1`, `true`, `yes`): a run wires the steps of a `call` sub-scenario like a scenario's own steps. A step dials the connection or group it picked, or the default connection of its type; a pinned environment and a message format apply; the step counts in the service stamp; the load refusals for provider connections and database probes judge it. Off (default): such a step keeps its catalog target and dials the environment's adapter of that name, and the orchestrator logs one WARNING per distinct finding that names the steps the setting would change. Off by default because it changes where the steps of existing sub-scenarios dial. `GET /system` reports it as `runtime.sub_scenarios_wired`; the portal shows it under Settings, System. The compose files pass the variable. See `docs/services.md`, "Sub-scenarios: when a `call` node counts". |

## Observability

See [Observability](./observability.md).

| Variable | Default | Effect |
|---|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | — | Enables OTLP tracing export (requires the OTel SDK installed). No-op when unset. |
| `CORS_ORIGINS` | localhost dev origins | Comma-separated browser origins allowed to call the service. |

Every service exposes `/health` (liveness), `/ready` (readiness), and
`/metrics` (Prometheus). The orchestrator adds `/status` (dependency aggregator)
and `/system` (this configuration's runtime posture, read by the portal).

## Secrets handling

Secrets (`AUTH_JWT_SECRET`, `API_TOKEN`, provider API keys) are read from the
environment. For production, inject them from a secret manager (Vault, AWS/GCP
secret manager, k8s Secrets) rather than committing them to a `.env` file. The
compose defaults (`dev-insecure-change-me`, `admin`/`admin`) are for local use
only — the **Settings → System** panel flags when you're still running them.

Key material inside **simulator and connection configs** (`mac.key`, `cvk`, `pvk`,
`mdk`, `bdk`, `session_key`, …) should be written as `${key.NAME}` references to
the test-data registry: the orchestrator resolves them through the service-gated
material endpoint when a simulator starts (ADR-0013), so the value never sits in
a config. Inline values still work but are treated as secrets: encrypted at rest
by `PAYPROBE_SECRET_KEY` and masked (`••••` + fingerprint) in every API read.

**Connections, environments and NATS servers are read masked** (since
2026-12-26, ADR-0021 phase 0). There is no setting for it.

- A mask is a reference to a secret the registry already holds. Save a
  document with its masks and every secret is kept, also under a new name or
  in a reordered list. To change a secret, type the new value over the mask.
- A mask that points at nothing stored, or that sits in a field that is not
  secret-named, is refused with 400 and the name of the field.
- The runtime reads the clear documents from `/material/connections`,
  `/material/environments` and `/material/nats-servers` on scenario-service.
  Allowed: the `orchestrator` and `payprobe-assistant` service tokens and an
  on-behalf-of token. A user token and the MCP server get 403.
- With `API_TOKEN` instead of JWT every service presents the same bearer, so
  these routes cannot tell the orchestrator from the MCP server. Use JWT
  (`AUTH_JWT_SECRET`) where that matters. In a dev `PAYPROBE_ENV` without
  auth every route is open, these included.
- Upgrade the orchestrator and scenario-service together. An orchestrator
  from before this change reads the ordinary routes, gets masks from a new
  scenario-service, and sends a mask to the target as if it were the
  credential: it has no check against that. A new orchestrator against an
  older scenario-service works, since it falls back to the ordinary routes.
- Test connection uses a stored secret for a mask only when a signed-in
  user asks. The MCP server and an agent are refused there and have to send
  the value itself.
- The Connections export shows masks. A run refuses a configuration that
  holds one and names the field.
- A NATS `creds` file path is secret-named, so it reads as a mask once saved.
- Cloning a bundled environment file that holds a literal secret into the
  registry needs that secret typed again: the registry never stored it.

**Message payloads are redacted where they are stored or shown**: the Network
Trace, a simulator's recent requests, the proxy capture and the Playground
history. Card numbers keep the first 6 and last 4 digits. PINs, PIN blocks,
CVV, track data, payment keys and HSM command data are removed: the stored
value is the marker `[removed:<kind>]`, which has no length (since ADR-0021
phase 1; this applies to every installation, with or without the security
module). Expiry, secret-named keys and credential headers are masked whole
with `*`. Run step results are kept as executed, except in a security run,
whose stream and summary are redacted and whose TCP wire trace holds sizes
and message types, no frame bytes: use test cards only. The HTTP client's
log line masks a card number in a URL, in every run. A Playground
entry saved as a scenario is built from the redacted history: the save
response names the values that were saved as stars or as a marker and have
to be typed again.

## Security test module (ADR-0021)

An optional part of the platform. Off by default. Phase 1 (the safety layer)
is built; no attack technique is.

| Variable | Default | Effect |
|---|---|---|
| `PAYPROBE_SECURITY_MODULE` | `0` | Read by the orchestrator on every request. `1`, `true`, `yes` or `on`: the `/security/*` routes work and `GET /modules` answers `{"security": true}`, so the portal shows the Security menu group. Anything else: every `/security/*` route answers 404 and the group is not shown. The worker-side refusals hold whatever the value is: an attack option without a signed scope fails with `scope_required`. The portal's **Settings → System** panel shows the state under "Optional modules", also while the module is off. |
| `SECURITY_DB` | `/data/security.db` outside a dev `PAYPROBE_ENV`, `:memory:` in dev | SQLite file with the authorisation records, the security runs and the audit chain. Every compose file sets `/data/security.db`. With the module on and the store in memory the orchestrator logs one WARNING at start and the Security page shows a banner. A path that cannot be opened stops the first `/security` call with an error that names `SECURITY_DB`. Back the file up with the data volume. |
| `PAYPROBE_SCOPE_KEY` | unset | Key that signs a run's scope. Unset: the orchestrator makes one at start, and a scope verifies in that process only. Not needed today: a security run executes inside the orchestrator, and load workers and flow hosts refuse a scope. It is not in the compose files or `.env.example`. |

Limits in code, not settings: 50 requests per second, 20,000 requests and
1,800 seconds per run; a record is valid at most 30 days. A record may ask
for less. Defaults on a new record: 5, 1,000 and 300.

Roles (a user token; a service token, an agent's token and the static bearer
get 403):

| Action | Route | Role |
|---|---|---|
| Set the class of an environment | `PUT /security/environments/{name}/classification` | `admin` |
| Create a record | `POST /security/records` | `admin` or `operator` |
| Approve a record | `POST /security/records/{id}/approve` | `security`, not the creator |
| Revoke a record | `POST /security/records/{id}/revoke` | `admin`, `operator` or `security` |
| Start a run | `POST /security/runs` | `admin` or `operator`, not the approver |
| Stop one run | `POST /security/runs/{id}/stop` | `admin`, `operator` or `security` |
| Stop all | `POST /security/stop-all` | any signed-in person |
| Resume | `POST /security/resume` | `security` |
| Read state, overview, records, runs, audit | `GET /security/...` | any authenticated caller |

The `security` role is given on the Users page like any other role.

**Dev mode.** While the caller has dev claims (no authentication configured),
`PAYPROBE_ENV` is `dev`, `development`, `test` or `local`, or
`AUTH_JWT_SECRET` is the compose placeholder, identities prove nothing. The
module then accepts targets on this machine only (127.0.0.0/8, ::1), allows
a person to approve their own record, and marks audit rows `dev`. The compose
files default to `PAYPROBE_ENV: dev`. To test another host: real sign-in, a
real `AUTH_JWT_SECRET`, a non-dev `PAYPROBE_ENV`.

**What a security run may contain.** Saved scenarios by id, `tcp` and `http`
steps only, against the hosts and ports of the record. Test card ranges are
BIN ranges registered under Test data and named on the record. Known limits
are in [SECURITY.md](../../SECURITY.md).

