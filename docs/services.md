# The service registry

A **service** is a system your organisation owns and tests: a switch, an issuer
host, a fraud API, an HSM farm. The registry answers three questions: what
exists and who owns it, how PayProbe reaches it in each environment, and which
scenarios cover it. A fourth follows from them: what the last run said about
it in each environment. Decision record: ADR-0022. This page describes phases
1 and 2 (built 2026-12-27).

## The model in four lines

| Thing | Holds | Home |
|---|---|---|
| Service | Who the system is: `title`, `description`, `owner`, `contact`, `tier`, `lifecycle`, `tags`, `links`, `depends_on` | `services.json` in scenario-service |
| Membership | One field, `service`, on the connection | The connection record |
| Interfaces of a service | The connections that name it, with their address per environment | Derived on every read |
| Scenarios that cover a service | The scenarios with a step that uses one of those connections | Derived, cached in the process |
| Services a run reached | `services` on the run: `{service: {scenario_ids, build, source}}` | The run record in the orchestrator (`runs.services`) |
| Last result of a service | One row per service and environment | `service_status` in the run database |

A service holds no host, no port and no secret. A connection belongs to one
service at most. Nothing ships installed: a fresh installation has no service.

## Register a system

1. Open **Services** in the menu and press **New service**.
2. Type the title. The name is suggested from it (`Card switch` gives
   `card-switch`). The name is the key that connections refer to. It cannot be
   changed after creation; the title can.
3. Set the owner, the tier and the lifecycle. Save.

| Field | Values and bounds |
|---|---|
| `name` | `^[a-z0-9][a-z0-9-]{1,62}$`, immutable |
| `title` | 120 characters at most |
| `description` | 4,000 characters at most |
| `owner` | 120 characters at most, free text. Information only: it restricts nothing |
| `contact` | 200 characters at most, free text |
| `tier` | `critical`, `standard` (default), `low` |
| `lifecycle` | `planned`, `active` (default), `deprecated`, `retired` |
| `tags` | 20 at most, 40 characters each |
| `links` | 20 at most, `{label, url}`. `http` and `https` only, no user or password in the URL |
| `depends_on` | 50 names at most, each a registered service, not itself |

## Put connections into a service

Three ways, all the same save of the connection:

- **Assign connections** on the Services page: one list of all connections, a
  select per row, a filter for the ones with no service.
- The **Service** field in the connection editor (Configure, Connections).
- The **Service** field on the naming step of each connection wizard.

The banner "N connections belong to no service" counts what is left. On the
Connections page the select above the type chips filters by service;
`/connections?service=<name>` and `/connections?service=none` are links.

An outbound connection is an **interface**: PayProbe calls the service. An
inbound connection is a **stand-in**: PayProbe listens in place of the
service.

## How "covers" is worked out

A scenario covers a service when one of its action steps reaches a connection
of that service. The rule is the one a run uses
(`payprobe_common/connection_resolution.py`, shared with the orchestrator):

| The step | Covers |
|---|---|
| picks a connection | that connection's service |
| picks a participant group | the service of every enabled, registered member |
| picks nothing | the service of the default connection of its adapter type |
| is a `call` node | what the sub-scenario covers, marked `via call` |
| is an `http` node with a typed URL | nothing: no connection is involved |

The list is a forecast, not a record of a run. It assumes
`PAYPROBE_DEFAULT_CONNECTION_RESOLUTION` is on (the default) and cannot see an
adapter that an environment defines inline under the same name. The record of
what a run reached is the run stamp below.

## What a run reached: the stamp

When the orchestrator builds a run it wires every step to a connection. It
then writes `services` on the run record: for each registered service the run
reaches, the ids of the scenarios that reach it.

```json
{"fraud-api": {"scenario_ids": ["scn-84a1ba53", "scn-3eea785c"], "build": null, "source": null}}
```

- It is read from the wired run, with the flags this orchestrator runs with
  and the environment's own adapters. The index is not consulted.
- `scenario_ids` are the ids of the run summary. A data-driven run lists one
  id per row (`<id>#r1`, `<id>#r2`).
- `build` and `source` are `null`. They are filled by phase 3.
- Fixture scenarios are not counted.
- The stamp is `{}` when the run reaches no registered service, when the
  registry could not be read at run build, and on runs stored before the
  stamp existed.
- A security run and a load run are not stamped.
- `GET /runs/{id}` returns it. The run report shows it as links to the
  Services page. It is not part of the run summary, so no sign-off hash
  changes.

## Run a service

`POST /runs` with `service` and `environment_name` runs every scenario that
covers the service. The orchestrator reads the list from the registry when
the run starts.

```bash
curl -X POST http://localhost:8100/runs \
  -H 'content-type: application/json' \
  -d '{"service": "fraud-api", "environment_name": "uat"}'
```

| Request | Answer |
|---|---|
| `service` alone | The run starts. Label `service: <name>` unless `label` is given |
| `service` with `scenarios`, `scenario_ids`, `project_id` or `set_id` | 400, naming the other key |
| a name that is not registered | 404 |
| a service no scenario covers | 400 |
| the registry cannot be read, or scenario-service is older than the route | 502 |

A run by service never falls back to another selection. The same request
works in a schedule (`POST /schedules` refuses the two-selector form when it
is saved; the service is resolved at each firing), in the MCP tool
`run_scenario` (`service=`) and in a workflow `run` node (`service` in the
request, refused beside another selector when the workflow is published; the
node needs its approved gate like every run node).

On the Services page the **Run** control of a service takes an environment
and starts that run after a confirmation. It is off, with the reason in its
tooltip, when no scenario covers the service or the orchestrator lists no
environment. Every signed-in user can start it.

## The status board

`GET /services/status` on the orchestrator answers one row per service and
environment: the verdict of the run that finished last there and reached the
service. Filters: `service`, `environment`.

```json
[{"service": "fraud-api", "environment": "uat", "run_id": "037a329e-...", "verdict": "failed", "finished_at": "2026-12-27T18:18:02+00:00"}]
```

The verdict is the worst status among the run's scenarios that reached the
service:

| Verdict | Meaning | Rank |
|---|---|---|
| `passed` | every scenario that reached the service passed | 0 |
| `blocked` | a scenario did not run because a component it needs was unhealthy | 1 |
| `error` | a scenario ended in an error, or with a status the board does not know | 2 |
| `failed` | a scenario failed | 3 |

`blocked` is worse than `passed`: a blocked scenario verified nothing about
the service. One failed run can leave a service `passed`, when the failure
was in a scenario that reaches another service.

A run files a row when all of these hold:

- the request names an environment (`environment_name`) and carries no inline
  `environment` document;
- the run reached the service (the stamp names it);
- the run is not cancelled, not a step-through debug run, not a security run.

A newer result replaces the row only when its run finished later. A failed
write of the board logs one WARNING in the orchestrator and does not fail the
run. Nothing else writes the table.

On the Services page a list row shows at most three chips, the worst first;
the detail shows all, and a chip opens the report of its run. The board comes
from the orchestrator. When it does not answer, the list and the detail still
show, without chips, with the reason and a "Try again".

## API (scenario-service, port 8000)

| Call | Answer |
|---|---|
| `GET /services` | `{services, total, unassigned_connections, owners, tags}`. Each service carries the counts `interfaces`, `stand_ins`, `scenarios`, `used_by`. Filters: `owner`, `tier`, `lifecycle`, `tag`, `q` |
| `POST /services` | 201 with the record. 409 when the name is taken, 422 for a field out of bounds, 400 for an unknown `depends_on` name |
| `GET /services/{name}` | The record plus `interfaces`, `scenarios`, `depends_on_services`, `used_by`. 404 when unknown |
| `PUT /services/{name}` | The saved record. The body has no `name`. 404, 422, 400 as above |
| `DELETE /services/{name}` | 204. 409 while a connection names it or a service depends on it; `detail` is `{message, connections, services}`. Nothing is cascaded |
| `GET /connections?service=<name>` | The connections of one service; `none` gives the ones with no service |
| `PUT /connections/{name}` with `service` | 400 when the name is not registered, 422 when it is not a valid name |
| `GET /connections/{name}/usage` | `{connection, scenarios, total}`: the scenarios with a step that reaches the connection. Each is `{id, name, how}`; `how` lists `pick`, `group`, `default`. 404 when unknown |

On the orchestrator (port 8100): `POST /runs` with `service`,
`GET /services/status`, and `services` in `GET /runs/{id}`, all described
above.

## Tools for models

| Tool | Where | Answer |
|---|---|---|
| `list_services` | assistant, agents, MCP | The list of `GET /services`, with the same filters |
| `get_service` | assistant, agents, MCP | The detail of `GET /services/{name}` plus `status`, the board rows of the service. When the orchestrator cannot be read, `status_note` says so instead |
| `run_scenario` with `service` | MCP | Starts the run by service |

Both service tools are read tools. No tool creates, changes or deletes a
service. A workflow starts a run by service only through a `run` node.

The assistant tool `delete_connection` asks `GET /connections/{name}/usage`
first. It refuses while a scenario reaches the connection: by a step that
picks it, through a group it is a member of, or as the default of a step's
type. It also refuses when the registry cannot answer. A bare step whose
`target` merely spells the connection's name is not a use.

An interface in `GET /services/{name}` shows the address (`host:port`, a URL
without user information, or a broker), the channel (subject or topic) and the
same per environment from the override matrix. It never shows a secret; the
routes are in the masked-read sweep of
`scenario-service/tests/test_secrets_masked.py`.

Every route needs the same credential as the other registry routes. No route
checks a role: every signed-in user can edit every service.

## Storage and upgrade

- The store is the file `services.json` beside the scenario database
  (`/data/services.json` in the compose files). The setting `SERVICES`
  overrides the path, like the other registries; no compose file sets it.
- With a PostgreSQL `DATABASE_URL` and no `SERVICES` path the store is in
  memory and is lost on restart. The other file registries behave the same.
- The file starts with `"format": 1`. A newer format or a file that is not
  valid JSON stops the start with an error and is never overwritten.
- An upgrade needs no migration. Old connections have no `service` field and
  load unchanged. A downgrade keeps working too: the older version ignores
  `services.json`, and it keeps the `service` key on a connection as an
  unknown extra key, which the old orchestrator would pass to the adapter.
  Clear the field before a downgrade.
- `service` is registry metadata. The orchestrator strips it before a worker
  sees the configuration (`_NON_ADAPTER_KEYS`, `_SKIP_CONN_KEYS`).

The run database (`RUN_DB`, orchestrator) changes with phase 2:

- At start the orchestrator adds the column `runs.services` (`ALTER TABLE`,
  nullable) and creates the table `service_status`. No step by hand. A run
  stored before the upgrade reads back with `services` = `{}`.
- The database can be read and written by the older orchestrator again: its
  statements name their columns, and it ignores the new column and table.
- **An orchestrator from before phase 2 ignores the key `service` on a run
  request.** It then takes its default selection, the bundled examples,
  against the named environment. Before a downgrade, and during an update
  where the orchestrator is the last to restart, remove or rewrite every
  schedule and every workflow `run` node whose request names `service`, and
  do not call `run_scenario(service=...)` on MCP. Update the orchestrator
  before the portal, the MCP server and agent-hub.
- The Services page protects its own Run control: an orchestrator that
  answers 404 on `GET /services/status` is older than phase 2, and Run stays
  off with that reason.
- Update scenario-service with or before the orchestrator. A run by service
  against a scenario-service without `GET /services/{name}` answers 502.

## Cost

The coverage index is built on the first read after a scenario, a connection
or a group changed, and kept in the process. Measured 2026-12-27 on an Apple
M2, Python 3.13.2, SQLite file store: 2,000 scenarios of 10 steps, 200
connections, 20 groups. Cold build 151 ms (median of the runs, 172 ms worst).
Warm read 0.40 ms. With the by-connection view of phase 2, on another
generated data set of the same size: 99 to 100 ms cold against 90 ms before
it, 0.25 ms warm. PostgreSQL timing is not measured. A run reads the index
only when it is started by service, once, through `GET /services/{name}`.

The stamp is one dictionary per run, built from what the run build already
resolved. The board is one statement per covered service when a run finishes.
It holds at most services times environments rows.

## Limits of this version

- **A run does not wire the steps of a `call` sub-scenario.** A step inside
  a called sub-scenario that picks a connection dispatches to the
  environment's adapter named by its `target`, not to the connection. The
  list marks such coverage `via call`: it is a forecast only. A run by
  service includes those scenarios, and can file no result for the service.
  The stamp counts a sub-scenario step only when the run placed its target.
  Open as ADR-0022 item 23.
- **The usage guard is the assistant's.** `DELETE /connections/{name}` and
  the MCP tool `delete_connection` do not ask for the usage: a person in the
  portal and a model on MCP can delete a connection that scenarios use. Open
  as ADR-0022 item 24.
- A board row is keyed by names. A service deleted and registered again
  under the same name shows the rows of its predecessor. A row for a deleted
  or renamed environment stays; nothing removes it.
- A run with an inline environment, a run on the default environment, a load
  run and a security run file no result.
- No build under test, no impact view, no contracts. Phases 3 and 4.
- No model tool writes a service. A model that may save a connection can set
  its `service`; the store refuses an unknown name.
- A saved simulator or a participant flow is not a member of a service; its
  connection is.
- The index lives in one process. scenario-service with file registries
  already runs as one instance.
- A connections file restored from a backup can name a service that is no
  longer registered. Such a connection loads and runs; its next save answers
  400 until the service is registered again or the field is cleared.
- A revert of an assistant or agent change restores a connection without its
  membership when the service it named was deleted in between. Everything
  else of the connection comes back.
