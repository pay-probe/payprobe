# ADR-0022: A service registry: the systems under test, their interfaces and their coverage

**Status:** Accepted (2026-12-27, on the owner's "start phase 1"). Phase 1 was built the same day and merged as PR #30. Phase 2 (runs and status) was built the same day and merged as PR #32 (57de997); its host click-through and a run against a live stack are owed. **Revised 2026-12-27** on the owner's word that the registry "is like a Postman with collections of methods call" and his choice "calls first": Decisions 24 to 31 make a service a collection of requests, and the remaining phases are reordered (the collection, then contracts as an import into it, then dependencies and builds, then bulk registration). Decisions 1 to 23 and action items 1 to 24 keep their numbers. Phase 3 (the collection) was built the same day and merged on 2026-12-28 as PR #33; its host click-through is owed. Phases 4 to 6 are not built. The owner asked for a decision ("how to manage the services, I am thinking like a registry"); the decisions of table T1 to T7 were taken for him and stay his to overrule, point by point.
**Date:** 2026-12-27
**Deciders:** David (platform owner)

## Context

An organisation that tests with PayProbe owns many services, and each service
exposes several APIs: an ISO 8583 host port, a REST API, Kafka topics, a
database. The platform knows how to reach each of them and how to test them.
It does not know that they exist as systems. Read on 2026-12-27 at
`feat/adr-0021-phase-1` `c60184e`.

### What exists and its limit

| Building block | Where | Limit for this problem |
|---|---|---|
| Connection: one named link (adapter, protocol, port, per-environment values) | `scenario-service/api/connection_store.py` (`ConnectionDraft`) | One link. Nothing says that three connections are one system. The list is flat, and it has no owner, tier or tag |
| Project and set: a scenario belongs to exactly one project | `scenario-service/api/store.py` (`projects`, `scenario_sets`) | Groups scenarios as a suite. It holds no connection. An end-to-end scenario crosses several systems and still has one project |
| Scenario `tags`, `category` | `scenario-service/models/scenario.py:208` | Free text on scenarios only. A typo is a new tag. A system with zero scenarios is invisible |
| Provider pack (ADR-0009) | `scenario-service/models/pack.py` | Installs connections, a simulator and scenarios once. The scenarios land in a project of their own (`scenario-service/api/main.py:2091`). Nothing ties the connections to it afterwards |
| Step catalog target | `scenario-service/models/catalog.py` (`TargetSpec`) | A palette entry (target plus actions), not a system |
| Run selection | `CreateRunRequest`, `orchestrator/api/main.py:456` | `scenario_ids`, `project_id`, `set_id`. No "run what covers system X" |
| Which scenarios use a connection | `_referenced_connection_names`, `scenario-service/api/main.py:1902` | Searches the serialized scenario for the quoted name. It misses a bare step, which resolves to the default connection of its type (contract section 3.11) |
| Build of the system under test | `provenance()`, `report_service/provenance.py:51`; shown as "Build (SUT)" on the sign-off page | See defect 1 |

### Facts the design has to respect

1. **One fact has one home.** The connection is the shape and the override
   matrix is the per-environment values (ATLAS section 4). Connection
   `endpoints[]` and a step-level connection by environment matrix were built
   and removed because they answered a question something else already
   answered (ATLAS section 10).
2. **How a step reaches a connection** (`_attach_connections` and
   `_attach_groups`, `orchestrator/api/main.py:964`, read in full):
   - The editor stores the pick in `step.config.connection`. It names a
     connection or a participant group. A group has several member
     connections.
   - An action step with no pick resolves to the default connection of its
     type (`_target_type_key`, `orchestrator/api/main.py:933`; `type_key`,
     `connection_store.py:240`). This needs
     `PAYPROBE_DEFAULT_CONNECTION_RESOLUTION` on (the default) and a default
     for that type. Otherwise the step stays on the environment's inline
     adapter, which is no connection.
   - A `call` node reaches further steps through its sub-scenario
     (`batch_targets`, `worker/engine/runner.py:267`).
   - An `http` node dials the URL typed into the node
     (`worker/engine/http_runner.py:302`). It uses no connection.
   - `environment_override` on a step changes the values, not the connection.
3. **Registry metadata must not reach the worker.** Three lists name the
   metadata keys of a connection: `_NON_ADAPTER_KEYS`
   (`orchestrator/api/main.py:921`), `_SKIP_CONN_KEYS`
   (`orchestrator/api/main.py:1047`, mirrored in
   `scenario-service/api/env_migration.py:30`) and the portal's `META_KEYS`
   (`portal/src/app/connections/connection.models.ts:676`).
4. **No service except agent-hub checks roles** (assessment item 9). Any
   authenticated caller can write any registry record.
5. **A new registry resource carries a checklist:** the masked-read sweep
   (`scenario-service/tests/test_secrets_masked.py`), journal plus
   `restore_one` for any assistant write tool (invariant 2), one handler in
   `agent_toolkit` plus one op in each backend (invariant 3), the generated
   MCP catalog, an empty installation (nothing seeded).

### Defects found on the way

1. `system_under_test` is never supplied. The certify route
   (`orchestrator/api/main.py:5717`) passes `pack`, `endpoints`,
   `triggered_by`, `baseline_run_id` and `playground_traffic` to
   `provenance()` and no build. Every sign-off shows an empty "Build (SUT)".
2. The delete guard for connections is a text search (row 7 of the table). A
   connection used only as the default of its type is reported as unused.
   *Closed in phase 2 (item 15).*
3. *Found in phase 2.* **A run does not wire the steps of a `call`
   sub-scenario.** `_attach_connections`, `_attach_groups`,
   `_attach_step_environments` and `_attach_message_formats` in
   `orchestrator/api/main.py` walk a scenario's own steps only. A step
   inside a called sub-scenario that picks a connection keeps its bare
   `target` and dispatches to the environment's adapter of that name; the
   connection it picked is used only when another step of the run placed it.
   Proven by `test_a_step_inside_a_called_sub_scenario_is_not_wired_so_it_is_not_stamped` in
   `orchestrator/tests/test_service_runs.py`. The index marks such coverage
   `via call`, so it forecasts coverage a run does not deliver. Open: item 23.
4. *Found in phase 2.* **The usage guard covers the assistant tool layer
   only.** `DELETE /connections/{name}` answers 204 for a connection that
   scenarios use, and the MCP tool `delete_connection` calls that route
   directly. A person in the portal and a model on MCP can still delete a
   connection in use. Both were so before this ADR. Open: item 24.

## Decision

**A service is a registry record that says who a system is. Where it is stays
on its connections. Membership is one field on the connection. Everything
else is derived.**

### The record

1. **A `Service` record lives in scenario-service**, in a file-backed store
   `services.json` beside the other registries (`_sibling_file("services")`,
   `:memory:` in tests). No new environment variable. The document starts
   with `"format": 1` and is written by temporary file plus rename.
2. **Fields:** `name` (key, `^[a-z0-9][a-z0-9-]{1,62}$`, immutable), `title`,
   `description` (4,000 characters at most), `owner` (team name, free text),
   `contact` (free text), `tier` (`critical`, `standard`, `low`),
   `lifecycle` (`planned`, `active`, `deprecated`, `retired`), `tags` (20 at
   most), `links` (20 at most, `{label, url}`), `depends_on` (50 service
   names at most), `builds` (Decision 11).
3. **A service holds no address and no secret.** No host, port, URL of an
   interface, credential or key. A link URL with user information
   (`user:pass@`) is refused with 400.
4. **`owner` is information, not permission.** It grants and restricts
   nothing. Access by owner waits for server-side roles (assessment item 9).
5. **The registry is empty on a fresh installation.** No seeder, pack or
   migration creates a service.

### Membership

6. **A connection names its service: `ConnectionDraft.service`, optional,
   one name.** A connection therefore belongs to one service at most, by
   construction. A save with an unknown service name is a 400. `service`
   joins the three key lists of fact 3, so the worker never sees it. No
   adapter reads a `service` key from a connection configuration today
   (checked 2026-12-27).
7. **Direction gives the role.** An outbound connection with a service is an
   interface PayProbe calls: the service under test. An inbound connection
   with a service is a stand-in: PayProbe listens in place of that service.
8. **Delete rules.** Deleting a connection needs nothing from the registry:
   the membership leaves with it. Deleting a service is a 409 while a
   connection names it or another service depends on it; the answer lists
   them. There is no cascade and no rename.

### Derived views

9. **Nothing below is stored on the service.**
   - *Interfaces* of a service: the connections that name it, with adapter
     type, direction and the per-environment address from the override
     matrix, read through the masked path.
   - *Scenarios* that cover a service: every scenario with an action step
     whose connection belongs to the service, by the ways of fact 2. A step
     that picks a group covers the service of every member. Each scenario
     is marked `direct` or `via call`. An `http` node with a typed URL
     covers no service: the registry cannot know where it lands.
   - *Used by*: the services whose `depends_on` names this one.
   - *Unassigned*: the connections with no service. The list is shown so the
     gap is visible.
10. **Step resolution lives once.** `_target_type_key` and `_conn_type_key`
    move to `payprobe_common/connection_resolution.py` with one function
    `step_connections(step, connections, groups)`. The orchestrator's
    `_attach_connections` and the registry index both call it. The index
    assumes the default flags and cannot see an environment's inline
    adapters, so it is a forecast. The record of what a run reached is the
    run stamp (Decision 12), which the orchestrator writes with its real
    flags. The index is built on demand and kept in the process until a
    scenario, a connection or a group is written. The file-backed registries
    already assume one scenario-service instance; the index has the same
    limit. Budget: 300 ms for a cold build at 2,000 scenarios. Measured
    2026-12-27 on an Apple M2, Python 3.13.2, SQLite file store, 2,000
    scenarios of 10 steps (3,648 bytes a document on average), 200
    connections, 20 groups: cold build 151 ms (median; 172 ms worst, of
    which 49 ms is the resolution itself and the rest is reading and parsing
    the documents), warm read 0.40 ms. PostgreSQL timing is not measured.
    Measured again the same day for phase 2, which adds the by-connection
    view to the same pass (item 15): same machine and sizes, another
    generated data set, median of 9. Before the view 90 ms cold (36 to 39 ms
    of it resolution), with the view 99 to 100 ms cold (40 to 43 ms
    resolution), warm 0.25 ms both.

### Runs, verdicts and builds

11. **Build under test.** `PUT /services/{name}/builds/{environment}` with
    `{version, source}` records what is deployed there. A person or the
    service's own deploy pipeline calls it. `version` and `source` are 200
    characters at most. The store adds `set_by` and `set_at`. The value is
    declared by the caller. Nothing verifies it against the running system.
12. **A run is stamped with what it covered.** When the orchestrator builds
    a run it already resolves every step to a connection. It writes
    `services` on the run document: `{name: {scenario_ids, build, source}}`,
    frozen at start. Cost: one dictionary per run, nothing per request.
13. **Provenance.** `provenance()` gains `services`, sorted by name, `[]`
    when none. Each entry is `{service, build, source, set_by, set_at}`, so
    a signer sees who declared the build. `system_under_test` keeps its
    shape `{build, source}` and is filled when the run covers exactly one
    service that has a build. Both enter the sign-off content hash. This
    closes defect 1.
14. **Run by service.** `CreateRunRequest.service` (with the existing
    `environment_name`) runs the scenarios that cover the service. It is a
    fourth selector beside `scenario_ids`, `project_id` and `set_id`. A
    request with `service` and another selector is a 400. A schedule stores
    the request and resolves the service at each firing. In a workflow
    `run` node (ADR-0020) `service` joins `ALLOWED_KEYS["scenario_run"]`
    (`agent-hub/agent_hub/runs.py:25`). It is frozen as a name at the gate
    and resolved at start, exactly as `project_id` is today. The gate rule
    of invariant 10 does not change.
15. **Status board.** On completion the orchestrator upserts one row per
    covered service into `service_status(service, environment, run_id,
    verdict, finished_at)` in the run database. The verdict is the worst
    status among the run's scenarios that cover the service. Rows at most:
    services times environments. The table is a projection of run history,
    never edited by hand. `GET /services/status` reads it.
16. **Impact.** `GET /services/{name}/impact` returns the service, the
    services that depend on it (visited set, depth 5 at most) and their
    scenarios: "this service changed, what do I run". Cycles are legal;
    a service that names itself is a 400.

### APIs: contracts on the interface

17. **A contract hangs on the connection, because it describes the
    interface.** First kind: an OpenAPI 3 document for an `http` connection,
    2 MiB at most, uploaded as a file. The server never fetches a contract
    from a URL: no new outbound door. It is parsed into operations (method,
    path template, `operationId`).
18. **Operation coverage.** An operation is covered when an action step on
    that connection matches its method and path template. An `http` node
    with a typed URL is not matched. The service view
    shows covered and uncovered operations. The `http` step editor offers
    the operations as a pick list.
19. **Other kinds reuse what exists**, in a later phase: gRPC from the
    descriptors the adapter loads, ISO 8583 from the bound message format,
    Kafka from the Avro subject (ADR-0016).

### Surfaces

20. **API (scenario-service):** `GET /services` (filter by owner, tier,
    lifecycle, tag, text; with interface and scenario counts and the
    unassigned count), `POST /services`, `GET /services/{name}` (record plus
    derived views), `PUT /services/{name}`, `DELETE /services/{name}`,
    `GET /connections?service=<name|none>`.
21. **Portal:** a top-level **Services** entry after Dashboard. List with
    filters and one status chip per environment. Detail with Interfaces
    (Test reuses the connection test), Scenarios (Run), Depends on, Used by,
    Builds. A banner "N connections belong to no service" opens the
    assignment. The connection editor and the wizards get a Service field.
    The Connections page groups and filters by service. The guide ships on
    the page.
22. **Models.** Read tools only: `list_services`, `get_service` in
    `agent_toolkit` and the MCP registry, phase 2. No service write tool. A
    model that may write a connection can set its `service` through the
    existing journalled connection tool, and the store refuses an unknown
    name.
23. **A service record is not an authorisation.** It names no target for the
    security module. ADR-0021 scopes stay exact `{scheme, host, port}`.

### The collection: the requests of a service (revision of 2026-12-27)

The owner's model, in his words: the registry "is like a Postman with
collections of methods call". Phases 1 and 2 answer who a system is, how to
reach it, what covers it and what the last run said. They do not show the
calls of a service, and no call can be sent from the page. What exists to
build on:

- A scenario step already is `{target, action, payload, assertions}` plus
  `config.connection`: the shape of one call (`Step` in
  `scenario-service/models/scenario.py`).
- The step catalog (`GET /catalog`) lists every target with its actions,
  typed parameters and response fields.
- Three places already execute or resolve one step:
  `POST /playground/execute` (a connection by reference, masked echo,
  per-user history; no assertions, no `${...}`, always `mode: real`),
  `POST /nodes/execute` (the editor's Execute step; the mock environment
  unless one is inlined, no connection wiring) and
  `POST /scenarios/step-frame-preview` (resolves one step the way a run
  does, dials nothing).

The word: **request**. `call` is already a node kind (it calls a
sub-scenario) and the page already says "via call".

24. **A service is a collection.** The service detail lists the requests of
    the service, grouped by the connection each one reaches, above the
    scenarios of several steps. A request shows its action, its name and
    how many checks it holds. This is the first thing under the header
    facts and the last results.
25. **A request is a scenario with exactly one step, and that step is an
    action.** It is not a new record. The index marks it (`request: true`,
    with `target` and `action`) in the rows it already builds, and the list
    summary counts `requests`. Everything a scenario has, a request has:
    validation, versions, duplicate, export and import, the project, the
    journal of an assistant write. It counts as coverage, the run by
    service runs it, the status board files it, the delete guard of the
    connection counts it. A one-step scenario saved before this revision is
    a request from the first read. Nothing is migrated.
26. **Send runs that one step now, built the way a run builds it.**
    `POST /playground/send-step` takes `{scenario, step_id, environment_name}`:
    the draft as it is on the screen, saved or not. The orchestrator builds
    it with the run's own build (`_resolve_run_covered`: environment
    document with its `mode`, connection by pick, group or type default
    under that environment, tables, test data, message format), resolves
    `${...}` with the scenario's effective variables, pools and generators,
    executes it with the run's step runner (`ScenarioRunner` over
    `WorkerEngine._execute_step`) and evaluates the step's assertions. One
    executor, one build: Send shows what a run would do with this step.
    - It keeps **no run record**, stamps nothing and files nothing on the
      status board. A single request must not replace the verdict of a full
      run.
    - An environment with `mode: mock` is answered by the mock adapter and
      the answer says `mode: "mock"`. Nothing is dialled.
    - A reference only a run can know (an earlier step's response) is a 400
      that names it. Nothing is sent with a literal `${...}` in it.
    - The echoed request and response pass the one redactor. Assertion
      values are redacted by their field path. A value of a secret variable
      is masked wherever it appears in the echo.
    - A send that reached a registered connection or group for real is
      recorded in the caller's Playground history, by reference to that
      connection. A mock answer and a step no connection was wired to are
      not recorded.
    - An attack option is refused as on every ordinary entry point
      (ADR-0021 Decision 9). `environment_name` is required.
    - Cost: one dial to the step's own target and one exchange. Timeouts
      are the connection's.
27. **Run stays what Decision 14 built.** "Run" on the page runs every
    scenario that covers the service, requests and longer scenarios
    together, as one run with a record and a board row. There is no "run
    the requests only" key on `POST /runs`: an orchestrator that does not
    know a key ignores it (see item 12), and a smoke run of the requests
    alone would overwrite a failed verdict with `passed`.
28. **The action is picked, never typed.** `connection_resolution` gains
    `targets_for_type`, the inverse of `target_type_key`, so the rule
    "which catalog targets fit this connection" has the same home as the
    rule it inverts. `GET /connections/{name}/actions` answers the catalog
    targets of the connection's type with their actions, parameters and
    response fields. The connection's own names come first: the named
    `actions` of an `http` connection (method and path, no query string)
    and the named `queries` of a `db_probe` connection (parameter names).
    The route returns names and shapes, no configuration value. The action
    is typed only when that list is empty (`grpc` and `mcp` have no catalog
    target).
29. **Nothing is seeded.** No request ships installed. The Playground's
    samples (one set per protocol family) are offered in the editor as
    "Insert sample": a person picks one, edits it and saves it.
30. **A stored request is test content, like any scenario.** Its payload is
    stored as the scenario store stores payloads. A credential belongs to
    the connection, a secret value to a secret variable. The request holds
    a reference to it, and Send masks its value in the echo.
31. **Models.** No new tool. `get_service` shows which covering scenarios
    are requests. A model that may write scenarios can already save a
    one-step scenario through the journalled scenario tool. No tool in
    `agent_toolkit.REGISTRY` or the MCP registry calls
    `/playground/send-step`. The MCP tool `playground_execute` exists since
    ADR-0007 and is not changed.

**Contracts after this revision (Decisions 17 to 19).** A contract still
hangs on the connection and is still uploaded, never fetched. What it
produces changes: its operations are offered as requests to add to the
collection (one click an operation, or all), and operation coverage is "an
operation with a request or a step". The details are decided when that
phase starts.

### Decisions taken for the owner

| # | Taken | The other way |
|---|---|---|
| T1 | Membership is a field on the connection (Decision 6) | A list of connections on the service |
| T2 | One connection, one service at most | A shared connection in several services |
| T3 | The name is immutable; `title` is the display name | Rename with a repoint of every reference |
| T4 | Services is a top-level menu entry | A child of Configure |
| T5 | No service write tool for models | Journalled `upsert_service` / `delete_service` tools |
| T6 | Contracts are uploaded, never fetched | Fetch from a URL behind an allowlist |
| T7 | Saved simulators and participant flows are not members; their connection is | A `service` field on each of them |
| T8 | A request is a one-step scenario (Decision 25) | A store of calls keyed by connection |
| T9 | The word is "request" | "Call", which is already the node that calls a sub-scenario |
| T10 | Send keeps no run record and files nothing on the board (Decision 26) | Every Send is a run in the history |
| T11 | No "run the requests only" (Decision 27) | A run key, or the page sending the ids |
| T12 | Send asks no confirmation: the button names the environment | A confirmation on every Send, as Run has |

## Options considered

### Option A: do nothing; tags, categories and a naming convention

Free. Scenarios have tags, connections have none. No owner, no dependency,
no build. A system with no scenario does not appear anywhere, and that is
the gap a test manager most needs to see.

### Option B: a label only, `service: "text"` on the connection, no record

Small (a day). It groups interfaces and gives derived scenarios. A typo
creates a second service. There is no place for owner, tier, dependencies or
builds, and a planned service cannot exist before its first connection.

### Option C: a thin record, membership on the connection, the rest derived (chosen)

The record holds only facts no other resource holds. One connection cannot
be in two services, the same way one `port` cannot disagree with itself.
Cost: one more registry resource and one shared resolution function.

### Option D: the service stores its lists of connections and scenarios

Easy to read. Two homes for one fact: a renamed or deleted connection leaves
a dangling name, and a hand-kept scenario list is wrong the day after it is
written. This is the shape of the features ATLAS section 10 lists as removed.

### Option E: extend the project into the service

No new resource. A scenario has exactly one project, so an end-to-end
scenario could cover one service only. Connections are global and belong to
no project. The project answers "which suite", the service answers "which
system".

### Option F: the service owns its endpoints per environment

One screen for everything. It moves host and port off the connection and
rebuilds `endpoints[]` and the step-level matrix, both removed.

### Option G: an external catalog as the source of truth, with live sync

Reuses a catalog the organisation may already keep. It adds an outbound
dependency and a credential, not every installation has one, and no external
catalog can hold the link from a service to a PayProbe connection. A file
import (the bulk registration phase) keeps the useful part.

### Options for the collection (revision of 2026-12-27)

**Option H: a store of calls keyed by connection.** A new file registry,
`{connection, name, action, payload, expected}`, with its own routes.
Pros: the list is exactly the collection; a call is not mixed with
scenarios. Cons: a second shape for one step and a second home for
assertions; it needs its own versions, export, journal branch, validation,
masked-read sweep and delete rule; a call would not count as coverage
unless the index learns a second source; "run all" needs a new key on
`POST /runs`, which an older orchestrator ignores.

**Option I: a request is a one-step scenario (chosen).** Pros: no new
store and no new shape; versions, export, the journal, coverage, the run by
service, the board and the delete guard hold on the first day; a request
grows into a scenario by adding a step. Cons: the scenario list also holds
single requests; "is a request" is derived from the step count, so adding a
second step moves a row from Requests to Scenarios.

**Option J: calls derived read-only from existing steps.** The distinct
`(connection, action)` pairs that scenarios already use, listed on the
service. Pros: nothing stored, size S. Cons: nothing can be saved or sent
with its own payload. It is a report, not a collection.

| | H call store | I one-step scenario (chosen) | J derived list |
|---|---|---|---|
| Save a call with payload and checks | yes | yes | no |
| Send one from the service page | yes | yes | no |
| Counts as coverage and runs with the service | needs a second index source | yes | n/a |
| New store, new shape | 1 file, 1 shape | no | no |
| New key on `POST /runs` | yes | no | no |
| Size | L+ | L | S |

## Trade-off analysis

| | A tags | B label | C record (chosen) | D stored lists | E project | F endpoints | G external |
|---|---|---|---|---|---|---|---|
| Groups a system's interfaces | no | yes | yes | yes | no | yes | no |
| Owner, tier, dependencies, build | no | no | yes | yes | partly | yes | yes |
| Shows a system with zero scenarios | no | partly | yes | yes | no | yes | no |
| A fact stored in two places | no | no | no | yes | no | yes | yes |
| New store | no | no | 1 file | 1 file | no | 1 file | no |
| New outbound dependency | no | no | no | no | no | no | yes |
| Size | 0 | S | M, then M, M, L, S by phase | M | M | L | L |

## Consequences

**Easier**

- One screen answers: what systems exist, who owns each, how to reach each
  in every environment, what covers it, what its last verdict was.
- A system with no scenario and a connection with no service are both
  visible.
- "Service X changed" becomes one run request, and with `depends_on` the
  run can include the services that call it.
- The sign-off names the build it judged.
- The connection delete guard can use the index instead of a text search
  (defect 2). Built in phase 2 for the assistant tool layer; see defect 4
  for the two paths it does not cover.

**Harder**

- One more registry resource to carry through fact 5 on every review.
- Step resolution has two callers. A change to default-connection rules must
  hold for the run and for the index; a parity test guards it (item 7).
- `service` is one more metadata key that must stay in three key lists
  (fact 3).
- The index is built by reading every scenario. Above the budget of
  Decision 10 it needs a stored row per scenario.
- `builds` is keyed by environment name, like the override matrix. A
  renamed environment leaves a stale key until the next write.

**Revisit**

- An `http` node with a typed URL belongs to no service and to no
  operation. If such nodes are common in an installation, the service view
  under-reports. Fix when it shows: let the node pick an `http` connection
  and keep only the path.
- "Covers" means "has a step that reaches it". A setup call to an HSM makes
  the scenario cover the HSM service. If the list gets noisy, weigh by
  assertions or let a step opt out.
- Write access by owner, when assessment item 9 (server-side roles) is built.
- Who may record a build. Today any authenticated caller, like every other
  registry write.

**Revision of 2026-12-27 (the collection)**

- Easier: a tester opens a service, sees what can be called, sends one call
  to a picked environment and reads the answer, without building a
  scenario first.
- Easier: a request that works becomes regression coverage by being saved.
- Harder: three entry points now execute one step (`/playground/execute`,
  `/nodes/execute`, `/playground/send-step`). They share
  `WorkerEngine._execute_step`; only the last one builds the step as a run
  does. A fourth is not added: a new need extends one of these.
- Harder: Send dials real systems from a page that used to be read-mostly.
  The environment is named on the button and a `mock` environment never
  dials.
- Revisit: fold `/nodes/execute` for action nodes into the run's build, so
  the editor's Execute step and Send cannot differ.
- Revisit: a folder level between the connection and the request, when one
  connection holds more requests than a list shows well.

**Out of scope here:**

- Service discovery. PayProbe does not find addresses; the operator
  registers them.
- Live sync with an external catalog.
- A fourth graph level or a canvas for service dependencies.
- Access control by owner.
- Service level objectives and consumer-driven contract testing.
- A service declared by a pack.

## Action items

### Phase 1: the registry and the page (M)

Built 2026-12-27 on `feat/adr-0022-service-registry`.

1. [x] `scenario-service/api/service_store.py`: model, bounds, `format: 1`,
   atomic write, `_sibling_file("services")`; tests for every bound and for
   the user-information refusal.
   *Found while implementing:* a link URL is held to `http` and `https`, not
   only to "no user information": a `javascript:` link would run in the
   portal of whoever clicks it. A file with a newer `format`, or one that is
   not valid JSON, stops the start and is never overwritten. A record with
   an unknown key still loads (`extra="ignore"` on read, `extra="forbid"` on
   write), so a newer version's file read by this one loses nothing until
   that record is saved. Decision 1 says "no new environment variable":
   none is needed and no compose file sets one, but `_sibling_file` gives
   every registry an override named after it, so `SERVICES=<path>` exists
   like `CONNECTIONS=<path>` does.
2. [x] `ConnectionDraft.service` with the unknown-name 400; `service`
   joins `_NON_ADAPTER_KEYS`, `_SKIP_CONN_KEYS`, its mirror in
   `env_migration.py` and the portal's `META_KEYS`; a test that no
   worker-shaped configuration carries it (single connection, group member,
   network start).
   *Found while implementing:* there is a fourth list, the local `skip` set
   in `_participant_listen_config`; it has the key too. A name of the wrong
   shape answers 422 (the framework's answer for a field out of bounds), a
   well-formed name that is not registered answers 400. An empty `service`
   is not stored, so old and new records without a service are identical.
   The store checks the name through a hook (`ConnectionStore.service_exists`)
   that `main.py` wires at start; a store built without it (the tests of
   other features) checks nothing. A connection file restored from a backup
   with a service that is no longer registered loads, and the next save of
   such a connection answers 400 until the field is cleared or the service
   is registered again.
   *Found in review:* the refusal broke a journal revert (CLAUDE.md
   invariant 2). A model updates or deletes a connection, a person then
   deletes the service it named, and the revert's save of the `before`
   state was refused, so the model's write stayed. `restore_one` in
   `payprobe_common/agent_toolkit.py` now restores such a connection
   without the membership. It reads the refusal by one shared phrase
   (`connection_resolution.UNKNOWN_SERVICE_PHRASE`), the same through the
   stores backend and the REST backend, and any other failure still fails.
   Four tests in `test_services.py`; two of them fail without the fix.
   Every place the orchestrator reads a connection document was read again
   for the key: the run, groups, load runs, Playground, simulators from a
   connection and diagnostics strip it through one of the lists; relay
   upstreams and the port, subject and topic claims pick single fields;
   Test takes the portal's worker-shaped configuration, which never
   carries it.
3. [x] Routes of Decision 20; the 409 on delete with the list of referents.
   *Found while implementing:* the routes live in their own module,
   `scenario-service/api/service_routes.py`, mounted by `main.py`.
   `GET /services` answers an object, `{services, total,
   unassigned_connections, owners, tags}`, not a bare list: the page needs
   the unassigned count and the filter values in the same read. The text
   filter is `q`. `builds` (Decision 11) is not in the phase 1 model; it
   arrives with phase 3 (phase 5 after the revision of 2026-12-27), and
   `extra="forbid"` refuses it until then.
4. [x] The new GET routes join the canary sweep in
   `test_secrets_masked.py`. The fixture puts a connection with a canary
   secret into a service, so the interface view is swept with content.
5. [x] `payprobe_common/connection_resolution.py`; the orchestrator imports
   it; no behaviour change. Orchestrator suite: 562 passed before, 567 after
   (the 5 new tests).
   *Found while implementing:* the module holds `conn_type_key`,
   `target_type_key`, `step_pick`, `defaults_by_type`, `default_for`,
   `group_members`, `step_connections` and `call_ids`.
   `_attach_connections` keeps its own loop, because it also writes the
   adapter map, and calls the shared pieces; the parity test of item 7 is
   what holds the two callers equal. `connection_store.type_key` delegates
   to the same function.
6. [x] The index (direct and `via call`, with a cycle guard) in
   `scenario-service/api/service_index.py`.
   *Found while implementing:* invalidation is by a key, not by write hooks:
   `(scenario revision token, connections revision, groups revision)`. The
   file stores count their saves. The scenario stores answer
   `revision_token()` from one aggregate statement (row count, active count,
   sum of versions, newest `updated_at`), so a write through any route, the
   assistant included, moves it without a hook to forget. A first version of
   the token went back to an old value after a create and a delete; the test
   `test_the_scenario_revision_token_moves_on_every_write` caught it. Both stores also
   gained `documents()`, one statement for every scenario document. Checked
   against PostgreSQL 15 in a throwaway container, removed afterwards.
7. [x] Parity test, `orchestrator/tests/test_service_registry_wiring.py`:
   13 kinds of step through the real `_attach_connections` and
   `_attach_groups` against `step_connections`, plus the case with
   default-connection resolution switched off.
8. [x] Measured; the number is in Decision 10.
9. [x] Portal: Services list, detail, unassigned banner, Service field in
   the connection editor and the wizards, filter on Connections, the guide;
   `ng build` on the host (exit 0, no warning from a file of this change).
   *Found while implementing:* built smaller than Decision 21 where the
   data does not exist yet. No status chip per environment (phase 2, item
   13), no Run button on the scenario list (item 12), no Builds panel
   (phase 3; phase 5 after the revision of 2026-12-27). An interface row links to the connection editor, where Test
   already lives, instead of a second Test button. The Connections page
   filters by service and shows the service on each row; it still groups by
   adapter family, since a second grouping axis made the list harder to
   scan. `/services` and `/services/<name>` are one route, so opening a
   service keeps the list and its filters. Clicked through in a headless
   Chrome against a scenario-service started from this branch on a scratch
   database: create with the unsaved-changes guard, assign, the refused
   delete, the filter links, the four wizards. Saving through a wizard was
   not exercised (it needs a live target). The owner's own click-through is
   owed. The pure functions have specs (`services/service.models.spec.ts`,
   and cases for `service` in `connection.models.spec.ts` and
   `nats-wizard.model.spec.ts`): 63 pass under the scratch jasmine shim,
   since the portal still has no test runner installed.
10. [x] Docs: ATLAS sections 4 and 13, `CLAUDE.md` (invariant 7 and the
    decision list), the skills `payprobe-run-and-operate`,
    `payprobe-config-and-flags` and `payprobe-architecture-contract`, the
    guide `docs/services.md`, both READMEs, a card on the in-app Docs page.

### Phase 2: runs and status (M)

Built 2026-12-27 on `feat/adr-0022-phase-2`, merged the same day as PR #32
(57de997). Verified by the suites
(orchestrator 750, scenario-service 528, payprobe-assistant 73, agent-hub 275,
mcp-server 189), a production portal build and a headless click-through
against a scenario-service and an orchestrator started from the branch on
scratch stores, with real mock-engine runs. Owed: the owner's click-through
and a run against a live stack.

11. [x] Run stamp `services` at run build (Decision 12).
    *Found while implementing:*
    - The stamp is read from the **wired run**, after `_attach_connections`
      and `_attach_groups` and before a pinned step is renamed to
      `<target>@<environment>`. It is what this orchestrator, with its real
      flags and this environment's inline adapters, reaches. The index is
      not consulted. `_attach_connections` returns what it placed and the
      service of each connection (`_Wiring`); `_attach_groups` returns the
      members of each inlined group.
    - It lives in a column of its own, `runs.services` (added by a defensive
      `ALTER TABLE`; an old row reads as `{}`), not in `summary`: the
      sign-off hashes the summary, and the stamp must not change a hash.
      `GET /runs/{id}` returns it as `services`.
    - Shape `{service: {scenario_ids, build, source}}`; `build` and `source`
      are `null` until phase 3 (phase 5 after the revision of 2026-12-27).
      `scenario_ids` are the ids the run summary
      reports, so a data-driven run lists `id#rN` per row.
    - Fixture scenarios are not counted. The stamp is empty when the
      registry cannot be read. Nothing of it reaches the environment or the
      scenario documents a worker sees.
    - A **security run** and a **load run** are not stamped. A security
      run's verdict is a finding; a load run has no verdict per scenario.
    - Defect 3 was found here. The stamp records what the run reaches, so a
      step of a sub-scenario counts only when its target was placed by the
      run.
12. [x] `CreateRunRequest.service` and the two-selector 400; `service` in
    `ALLOWED_KEYS["scenario_run"]` of `agent-hub/agent_hub/runs.py` with a
    test that the node still needs its gate (Decision 14).
    *Found while implementing:*
    - Only `service` is strict: `service` with `scenarios`, `scenario_ids`,
      `project_id` or `set_id` is a 400 that names the other key. The older
      selectors keep their silent precedence among themselves, since stored
      schedules rely on it.
    - A run by service never falls back to another selection. Unknown
      service 404. No covering scenario 400. Registry unreachable, or a
      scenario-service older than the route, 502. The label defaults to
      `service: <name>`.
    - `POST /schedules` refuses the two-selector request when it is saved;
      the service is resolved at each firing, and a firing for a deleted
      service fails with the 404.
    - In agent-hub `service` also joins `SELECTORS["scenario_run"]`, and
      `EXCLUSIVE_SELECTORS` refuses `service` beside another selector when
      the workflow is published, so the refusal does not wait for the run.
    - The MCP tool `run_scenario` takes an optional `service`.
    - `CreateRunRequest` ignores unknown keys, so an orchestrator from
      before this phase drops `service` and runs its default selection (the
      bundled examples) against the named environment. "Never falls back"
      holds only on an orchestrator that knows the key. Order of an update:
      orchestrator first. Before a downgrade: remove `service` from stored
      schedules and workflow `run` nodes (`docs/services.md`, Storage and
      upgrade). The portal keeps Run off when the board route answers 404,
      which is how an older orchestrator shows.
    - Portal: a **Run** control on the service detail. It sends the service
      name and one environment name. It is off, with the reason, when no
      scenario covers the service or the orchestrator lists no environment.
      No environment is preselected unless the platform's active
      environment is in the list.
13. [x] `service_status` table in the run database, upsert on completion,
    `GET /services/status` (Decision 15); status chips on the portal list.
    *Found while implementing:*
    - Verdict order, worst last: `passed`, `blocked`, `error`, `failed`
      (`run_store.SERVICE_VERDICTS`). `blocked` is worse than `passed`: a
      blocked scenario verified nothing about the service. An unknown
      scenario status counts as `error`. When no covering scenario has a
      result the service takes the run's own status.
    - The environment key is the request's `environment_name`, and only
      when the request carries no inline `environment`. A run on an inline
      or the default environment files nothing.
    - No row for a cancelled run, a step-through debug run, a security run
      or a run that covered no service.
    - The upsert keeps the run that **finished** last
      (`WHERE excluded.finished_at >= service_status.finished_at`), so a
      slow old run cannot overwrite a newer result.
    - A failed board write logs one WARNING and never fails the run.
    - Rows are keyed by name and outlive what they name. A deleted service
      or environment keeps its rows; a service registered again under the
      same name shows its predecessor's rows. The reader joins the board to
      the registry.
    - Portal: one chip per environment on the list row (at most three,
      worst first) and on the detail, where a chip opens the run's report.
      The board is read from the orchestrator on its own; the list renders
      without chips, and says why, when the orchestrator does not answer.
      The run report names the services a run reached.
14. [x] Read tools `list_services`, `get_service`: one handler in
    `agent_toolkit`, one op in each backend, MCP registry, `gen_catalog.py`.
    *Found while implementing:* `get_service` adds the board rows of the
    service as `status`, best effort; when the orchestrator cannot be read
    the answer carries `status_note` instead. The route handlers and
    `StoresBackend` share the pure builders `summarize` / `describe` in
    `service_routes.py`. `test_no_tool_writes_a_service` pins T5 in both
    registries. The generated catalog lists 257 tools.
15. [x] The connection delete guard reads the index (defect 2).
    *Found while implementing:*
    - One route, `GET /connections/{name}/usage`, answers
      `{connection, scenarios: [{id, name, how}], total}` with `how` a list
      of `pick`, `group`, `default`. The index builds the by-connection view
      in the same pass (cost in Decision 10). The route is in the
      masked-read sweep.
    - The `delete_connection` handler asks one backend op,
      `connection_usage`. It **fails closed**: when the registry cannot
      answer, nothing is deleted. `ToolContext.referenced_connections` and
      the two text searches (scenario-service and payprobe-assistant) are
      removed.
    - agent-hub passed no reference set before, so a `full` agent's
      `delete_connection` was not guarded at all. It is now.
    - A bare step whose `target` spells a connection's name is not a use;
      the text search counted it. Pinned by a test.
    - The guard is the tool layer's (invariant 6). Defect 4 records what it
      does not cover.

### Phase 3: the collection (L)

Order of the phases after the revision of 2026-12-27. Built 2026-12-27 on
`feat/adr-0022-calls`, merged 2026-12-28 as PR #33. Verified on the build day: scenario-service 532
passed, orchestrator 766, mcp-server 192, payprobe-assistant 73, agent-hub
275, report_service 49, worker 1064; portal production build exit 0 with
the 11 warnings `main` has; a headless click-through of 26 steps against a
scratch stack: real sends to an ISO 8583 simulator, to an `http`
connection's own named action and, through the API, to a named query of a
SQLite `db_probe` connection. Not sent for real: `grpc`, NATS, Kafka,
payShield. The host click-through is owed.

25. [x] The index marks requests (`request`, `target`, `action` on each
    covering scenario; `requests` in the list summary).
    `connection_resolution.targets_for_type`;
    `GET /connections/{name}/actions` in the masked-read sweep
    (Decisions 25 and 28).
    *Found while implementing:*
    - The mark also carries `checks`, the number of assertions of the step,
      so the list shows a request without a check as such.
    - `type_family` is the second half of the inverse: `tcp/iso8583`,
      `tcp/header_echo` (with `payshield` and `hsm_client`) and `db_probe`
      are families. A test holds it against `target_type_key` for every
      catalog target.
    - **Defect fixed:** `target_type_key` had no branch for `insight` and
      `mcp`, so a bare step on one of them fell through to `tcp/iso8583`
      and Phase C of `_attach_connections` re-pointed it at the default
      ISO 8583 connection. Both now answer their own type. Reproduced by
      `test_a_step_of_an_adapter_of_its_own_is_not_sent_to_the_iso_default`
      before the fix.
    - The actions route answers 404 for an unknown connection and an empty
      list for a type with no catalog target (`grpc`, `mcp`).
26. [x] `POST /playground/send-step` (Decision 26): the run's build, the
    environment's mode, `${...}` resolution with the 400, assertions, the
    redacted echo, the Playground history, no run record. Tests for each
    (`orchestrator/tests/test_send_step.py`, 15 tests against a real
    `TcpResponder`).
    *Found while implementing:*
    - The step runs through `ScenarioRunner`, not the bare
      `_execute_step`, so `pick`, retries, the step timeout and the
      masking of secret-variable values are the run's own code.
    - The draft is deep-copied and cut to the one step; `parent` is
      dropped, so a step taken out of a loop container is sent once.
    - An unsaved draft has no id: its variables are resolved through
      `POST /variables/resolve` with the draft's project. A saved one adds
      its attached variable sets.
    - The 400 for an unresolved reference is raised before an adapter is
      built. `_unresolved_references` is shared with
      `step-frame-preview`. It names the path and the references that do
      not resolve, never the text around them: the preview used to repeat
      the whole field, which can hold a card number or a resolved secret
      beside the reference (invariant 8). Pinned by a test.
    - History: only a real send that the build wired to a registered
      connection or group. The entry holds the connection's name, never
      its configuration.
    - `GET /environments` carries `mode` (`mock` or `real`) for every
      entry, so the page says "mock" before the send.
    - The answer carries `services`, the services the step reached, read
      from the same wiring as the run stamp. Nothing is stored from it.
27. [x] Portal: the Requests section of the service detail, grouped by
    connection, with a filter; the request editor (connection, picked
    action, payload, checks, Insert sample, Send to a named environment,
    the answer with the result of each check, save, duplicate, delete, the
    unsaved-changes guard, "open in the scenario editor").
    *Found while implementing:*
    - A request opens at `/services/<name>?request=<id>`; a new one at
      `?request=new&connection=<name>`. The collection stays beside the
      editor.
    - A new request is saved as a `component` scenario with the step id
      `step_001`. Saving an existing one changes only the name, the
      description and the step's target, action, payload, assertions and
      connection pick; everything else of the document is kept.
    - The filter appears above 8 requests. The Scenarios section lists
      only the scenarios of several steps.
    - The route has a `canDeactivate` guard and the editor a
      `beforeunload` guard: the Services page had none before.
    - Not in the editor: scenario variables, pools, tags, retries and the
      step timeout. "Open in the scenario editor" is the way to them.
28. [x] `get_service` carries the request mark; a test that no tool in
    either registry sends a step (Decision 31):
    `mcp-server/tests/test_no_send_step_tool.py`. The generated MCP
    catalog did not change.
29. [x] Docs: `docs/services.md`, ATLAS, `CLAUDE.md`, the skills, the page
    guide.

### Phase 4: contracts fill the collection (L)

Re-read by the revision of 2026-12-27: an uploaded contract offers its
operations as requests (see the note under Decision 31). Items 19 to 21
keep their numbers; item 20 becomes "operations offered as requests, and
operation coverage".

19. [ ] Contract store keyed by connection, OpenAPI 3 upload, the 2 MiB
    bound, operations parser.
20. [ ] Operation coverage in the service view; operation pick list in the
    `http` step editor.
21. [ ] gRPC, ISO 8583 and Avro kinds (Decision 19).

### Phase 5 (was phase 3): dependencies and builds (M)

16. [ ] `GET /services/{name}/impact`; "Run with dependents" on the page.
17. [ ] `PUT /services/{name}/builds/{environment}`; Builds panel.
18. [ ] `provenance()` gains `services` and fills `system_under_test`
    (Decision 13); a test that a sign-off stored before this change still
    reads; the report and the sign-off page show the list.

### Phase 6 (was phase 5): bulk registration (S)

22. [ ] `POST /services/import` for a JSON file, with a dry run that lists
    what would be created; no network call.

### Open, not assigned to a phase

23. [ ] Wire the steps of `call` sub-scenarios (defect 3): the four
    `_attach_*` passes walk `subflows` too. It changes where existing
    sub-scenario steps dial, so it needs the owner's decision and a flag
    with the default off (change control, reversibility). Until then the
    index's `via call` is a forecast only.
24. [ ] Decide the delete of a connection in use outside the assistant
    (defect 4). Recommended: the MCP tool `delete_connection` asks
    `/connections/{name}/usage` first and refuses, and the portal's delete
    confirmation shows the count; the route stays as it is, because the
    assistant's journal revert deletes through it.
