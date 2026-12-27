# The service registry

A **service** is a system your organisation owns and tests: a switch, an issuer
host, a fraud API, an HSM farm. The registry answers three questions: what
exists and who owns it, how PayProbe reaches it in each environment, and which
scenarios cover it. Decision record: ADR-0022. This page describes phase 1
(built 2026-12-27).

## The model in four lines

| Thing | Holds | Home |
|---|---|---|
| Service | Who the system is: `title`, `description`, `owner`, `contact`, `tier`, `lifecycle`, `tags`, `links`, `depends_on` | `services.json` in scenario-service |
| Membership | One field, `service`, on the connection | The connection record |
| Interfaces of a service | The connections that name it, with their address per environment | Derived on every read |
| Scenarios that cover a service | The scenarios with a step that uses one of those connections | Derived, cached in the process |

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
what a run reached is planned as the run stamp of ADR-0022 phase 2.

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

## Cost

The coverage index is built on the first read after a scenario, a connection
or a group changed, and kept in the process. Measured 2026-12-27 on an Apple
M2, Python 3.13.2, SQLite file store: 2,000 scenarios of 10 steps, 200
connections, 20 groups. Cold build 151 ms (median of the runs, 172 ms worst).
Warm read 0.40 ms. PostgreSQL timing is not measured. A run never reads the
index.

## Limits of this version

- No run is stamped with the services it covered, there is no status per
  service and no "run by service". These are phase 2.
- No build under test, no impact view, no contracts. Phases 3 and 4.
- No model tool reads or writes a service. A model that may save a connection
  can set its `service`; the store refuses an unknown name.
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
