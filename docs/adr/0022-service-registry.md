# ADR-0022: A service registry: the systems under test, their interfaces and their coverage

**Status:** Accepted (2026-12-27, on the owner's "start phase 1"). Phase 1 was built the same day and merged as PR #30. Phase 2 (runs and status) was built the same day and merged as PR #32 (57de997); its host click-through and a run against a live stack are owed. **Revised 2026-12-27** on the owner's word that the registry "is like a Postman with collections of methods call" and his choice "calls first": Decisions 24 to 31 make a service a collection of requests, and the remaining phases are reordered (the collection, then contracts as an import into it, then dependencies and builds, then bulk registration). Decisions 1 to 23 and action items 1 to 24 keep their numbers. Phase 3 (the collection) was built the same day and merged on 2026-12-28 as PR #33; its host click-through is owed. Phase 4 (contracts fill the collection) had its details decided on 2026-12-28 (Decisions 32 to 41) and items 19 and 20 were built the same day and merged as PR #34; its host click-through is owed; item 21 (the other contract kinds) is open. Phase 5 (dependencies, builds and provenance) had its details decided on 2026-12-28 (Decisions 42 to 50, with the New service wizard the owner asked for that day) and items 16 to 18 and 34 to 38 were built the same day and merged as PR #35; its host click-through is owed. Phase 6 (bulk registration) had its details decided on 2026-12-29 (Decisions 51 to 58) and items 22 and 39 to 42 were built the same day and merged as PR #36; its host click-through is owed; item 43 (membership by file) is open. Item 23 (a run wires the steps of `call` sub-scenarios, Decisions 59 to 61) was built 2026-12-30 on the owner's "fix the call sub-scenarios finding" and merged as PR #37, behind `PAYPROBE_WIRE_SUB_SCENARIOS`, which is off by default; turning the default on (item 45) waits for a run in his environment. Item 24 (the delete of a connection in use outside the assistant, Decisions 62 to 64) was built 2026-12-30 on the owner's "fix the connection delete finding", on the branch `fix/adr-0022-connection-delete-guard`: the MCP tool `delete_connection` asks the usage first and refuses, and the Connections page shows who uses a connection before a delete and a rename; the route stays as it is; its host click-through is owed; items 46 and 47 are open. The owner asked for a decision ("how to manage the services, I am thinking like a registry"); the decisions of table T1 to T7 were taken for him and stay his to overrule, point by point.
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
   *Closed behind a setting 2026-12-30 (item 23, Decisions 59 to 61).* With
   `PAYPROBE_WIRE_SUB_SCENARIOS=1` the four passes wire the steps of a
   sub-scenario too. The setting is off by default, so the lines above still
   describe an installation that has not set it.
4. *Found in phase 2.* **The usage guard covers the assistant tool layer
   only.** `DELETE /connections/{name}` answers 204 for a connection that
   scenarios use, and the MCP tool `delete_connection` calls that route
   directly. A person in the portal and a model on MCP can still delete a
   connection in use. Both were so before this ADR.
   *Closed 2026-12-30 (item 24, Decisions 62 to 64).* The MCP tool asks the
   usage first and refuses a connection in use. The Connections page shows
   who uses a connection before a delete and before a rename, and the person
   decides. The route still deletes without asking, by decision.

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
operation with a request or a step". The details were decided when the
phase started, on 2026-12-28: Decisions 32 to 41.

### Contracts fill the collection (details of 2026-12-28)

What the code fixes before any choice is made
(`worker/adapters/http/adapter.py`): an action step on an `http` connection
is `{action, payload}`. The method and the path come only from the
connection's own `actions[name]`. `${request.x}` in the path is filled from
the payload, and the whole payload is the body of a write method. There is
no slot for a query parameter except a query string written into the path.
An action name the connection does not hold is sent as `POST base_url/`, or
as `GET` when the payload is empty.

32. **The connection's `actions` stay the one home of what is sent.** A
    contract is a reference the connection is compared with. It is never
    read when a run or Send builds a step: the orchestrator and the worker
    do not know it exists. Adding an operation to the collection writes the
    named action the connection lacks and creates the request (Decision
    36). Deleting a contract therefore breaks no request and no scenario.
33. **The contract record.** A file-backed store in scenario-service
    (`contracts.json` beside the other registries, format marker `1`),
    keyed by connection name, one contract a connection, `http`
    connections only. It keeps what was read, not the document: `kind`
    (`openapi`; the record is neutral so the kinds of Decision 19 fit it),
    `title`, `version`, the `openapi` version string, `sha256` and `size`
    of the uploaded bytes, `file_name`, `uploaded_at`, `uploaded_by`, the
    path part of each `servers` URL (never the host), and the operations.
    An operation is `{id, name, method, path, summary, tag, deprecated,
    params, body, payload, responses, issue}`: `id` is the method and the
    path template as written (`GET /orders/{orderId}`), `name` the action
    name it proposes, `payload` a skeleton to start a request from.
    Nothing is put on the connection document, so the metadata key lists of
    invariant 7 do not change.
34. **Upload.** `PUT /connections/{name}/contract` takes the document as
    the raw request body, JSON or YAML (`?file_name=` is kept for display).
    No multipart: the service has no dependency for it. The body is read as
    a stream and refused with 413 past 2 MiB, whatever `Content-Length`
    says. YAML is read with the safe loader. Only OpenAPI 3.0 and 3.1 are
    read; a Swagger 2 document is a 400 that says so. Only local `$ref`
    (`#/...`) are followed, with a depth bound of 8 and a cycle guard; an
    external `$ref` is never fetched and leaves an empty value. More than
    2 000 operations is a 400. Parsing runs off the event loop. A second
    upload replaces the first and the answer lists the operations added,
    removed and changed since. `DELETE /connections/{name}/contract`
    removes it. `GET /contracts` lists every contract. The service's
    general request limit (`MAX_BODY_BYTES`, 1 MiB) does not apply to this
    one route: its limit is the contract bound, and the nginx location of
    the registry allows 3 MiB so the registry's own 413 is the answer a
    caller reads.
35. **Naming and mapping.** The action name is the `operationId` when it
    matches `^[A-Za-z0-9_.-]{1,80}$`, else `<method>_<path words>`; a second
    use of a name inside one contract gets `_2`. `{orderId}` in the path
    becomes `${request.orderId}`. An operation whose path parameter name
    cannot be referenced that way (anything outside `[A-Za-z0-9_-]`) is
    listed with an `issue` and is not offered. A body of
    `application/json` is the payload; `application/x-www-form-urlencoded`
    sets the action's `content_type: form`; any other body kind is listed
    as an issue and the request is created with the parameters only. A
    JSON body that is not an object is listed the same way, because a
    payload is an object. Header and cookie parameters are listed and not
    sent: headers belong to the connection. The sample payload holds the
    path parameters, the required query parameters and the body's sample;
    an optional query parameter is named in the action's `query` and is
    sent once the tester adds it to the payload.
    `servers` is not applied: the connection's `base_url` is the home of
    the address in each environment, and the page shows the contract's
    server path beside it so a missing `/v1` is seen.
36. **Adding operations.** `POST /connections/{name}/contract/requests`
    with `{operations: [id, ...]}` or `{all: true}`, and an optional
    `project_id`. For each operation it makes sure of two things,
    independently: the connection holds an action with that method and
    path (an existing one of any name is reused; else it is added under
    the proposed name, or under `<name>_2` when that name is taken by a
    different call), and a request of that action exists on the connection
    (else a one-step scenario is created through the scenario store's own
    validation and create). A second call changes nothing. One call
    creates 200 requests at most and answers how many remain. The answer
    lists what was added, what existed and what failed. The connection is
    changed in the store under its lock, on the stored document: no masked
    read is written back. A created request carries one check when the
    contract documents a 2xx answer: `status_code eq <the lowest 2xx>`.
37. **Two keys on an `http` action, opt-in, so a generated request is
    sent correctly.** `query: [names]`: the payload keys of those names
    are sent as query parameters when the payload holds them. `body_omit:
    [names]`: those payload keys stay out of the body of a write method
    (path and query parameters that the body schema does not also name).
    An action without the keys is sent exactly as before. A worker from
    before this change ignores both: it sends no query parameter and
    leaves the names in the body.
38. **Operation coverage.** An operation is covered when an action step
    that reaches the connection (the index's rule: pick, group member or
    type default) resolves to the operation's method and path template.
    The step's action is resolved the way the adapter resolves it, by one
    function both call (`payprobe_common/http_actions.py`). Templates are
    compared with the parameter names removed, the query string cut and a
    trailing slash dropped. Three states: `request` (a one-step scenario
    covers it), `scenario` (only a step of a longer scenario does), `none`.
    The view also lists the connection's actions that match no operation.
    An `http` node with a typed URL is still not matched (Decision 18).
39. **Where it shows.** A service's interface row and the list summary
    carry the counts (`operations`, `covered`). The Requests section shows,
    on each `http` connection, the contract line and opens the operations:
    filter, state per operation, "Add" and "Add all". The request editor's
    action list (`GET /connections/{name}/actions`) gives a contract
    operation's summary and sample payload on the connection's own action.
    The same list is the pick list of item 20: there is one list of what a
    connection can be asked.
40. **Lifetime.** A contract outlives its connection. Deleting a
    connection does not delete its contract, because the assistant's
    journalled delete is reverted from `before` and a cascade would not
    come back. A contract whose connection is not registered is marked
    `orphan` in `GET /contracts` and can be deleted there. A connection
    registered later under the same name shows it again, with its upload
    date.
41. **What a contract may hold.** It is uploaded by an authenticated
    caller and is test content, like a scenario payload. Example values
    become the sample payload, except under a secret-named key
    (`crypto.is_secret_key`), where the sample is empty. Security schemes,
    server hosts and everything else in the document are not kept. The
    store holds no secret, so nothing in it is encrypted. Both GET routes
    are in the masked-read sweep. No tool for models uploads, deletes or
    adds: the read tools show the counts through `get_service`.

### Builds, impact and the wizard (details of 2026-12-28, phase 5)

Decisions 11, 13 and 16 say what phase 5 adds. The points below say how,
and add what the owner asked for on 2026-12-28: "adding new service will be
more advanced experience if it will be provided by wizard style".

42. **Where a build is kept.** `builds` is a key of the service document:
    `{environment: {version, source, set_by, set_at}}`, 50 environments a
    service at most. Only the two build routes write it. `PUT
    /services/{name}` neither takes it nor drops it: a body with `builds`
    is a 422, like any unknown key, and a save keeps the stored builds as it
    keeps `created_at`. `services.json` stays format 1: the key is additive
    and a file without it reads as before.
43. **The build routes.** `PUT /services/{name}/builds/{environment}` takes
    `{version, source}`: `version` 1 to 200 characters, `source` 0 to 200.
    The environment must be registered: an unknown name is a 400, so a
    pipeline with a typing error is told. A `source` that is a URL with user
    information is refused with a 422, like a link with a credential
    (Decision 3). A 51st environment on one service is a 400. The store sets `set_by` from the
    verified token (`sub`, else `email`) and `set_at`. A PUT with the stored
    `version` and `source` writes nothing and keeps `set_by` and `set_at`:
    they say who declared this build first, and when. `DELETE` on the same
    path removes the entry and accepts any stored key, so the stale key of a
    renamed environment can be cleared. A build write does not rebuild the
    coverage index.
44. **The stamp carries who declared.** An entry of the run stamp is
    `{scenario_ids, build, source, set_by, set_at}` (Decision 12 named the
    first three). The orchestrator reads the declared builds once when it
    starts a run: one `GET /services`, only for a run that covers a service
    and names a registry environment. A run on an inline environment has no
    build: builds are keyed by registry environment names, as the status
    board is. When the registry does not answer, the stamp holds nulls, the
    log gets one WARNING and the run starts: a missing build never stops a
    test. Nothing reads the registry for a build after the start.
45. **Provenance reads the stamp.** `provenance()` gains `services`: one
    entry `{service, build, source, set_by, set_at}` for every service of
    the stamp, sorted by name, `[]` without a stamp. `system_under_test` is
    `{build, source}` when the run covered exactly one service and that
    service had a build; in every other case it stays as the caller gave it
    (`null` today). A run that covered two services names no single system
    under test, even when only one of them had a build. Both values enter
    the content hash of a sign-off frozen from now on. A stored sign-off is
    never hashed again, so the sign-offs from before the change keep their
    hash and read as before, with no `services` key.
46. **Impact.** `GET /services/{name}/impact` returns `service`, `depth`
    (5 at most, `?depth=` may lower it), `truncated` (a dependent exists
    beyond the depth), `services` (the service itself at depth 0, then every
    service reached over `used by`, breadth first, each with `depth` and
    `through`: the service it was reached from) and `scenarios` (every
    scenario that covers one of them, once, with the services of the set it
    covers, the `direct` / `via call` mark and the request mark). A visited
    set makes a cycle harmless.
47. **Run with dependents.** `CreateRunRequest.with_dependents`, a flag
    that is valid only beside `service`: without `service` it is a 400. The
    orchestrator then takes the scenarios from the impact route instead of
    the service view. `service` stays the only selector (Decision 14). The
    rule "never falls back to another selection" holds: a registry that
    does not know the impact route is a 502, not a run of the service
    alone. A schedule stores the flag with the request. The MCP tool
    `run_scenario` and a workflow `run` node carry it too, so the four
    entry points of Decision 14 keep one request shape.
48. **A verdict names the build it judged.** A row of `GET
    /services/status` gains `build`: the build in the stamp of the row's
    run, read by a join, with no new column. The Services page compares it
    with the build declared now. When they differ, the chip of that
    environment says the declared build is not tested yet. This is the
    reason to declare a build at all: the board stops saying "passed" for
    a version it never saw.
49. **No tool for models declares a build.** A declared build enters a
    signed hash. `get_service` shows the builds; no tool in
    `agent_toolkit.REGISTRY` or the MCP registry writes one
    (`mcp-server/tests/test_no_contract_tool.py` gains the check).
50. **A new service is created in a wizard.** "New service" opens
    `/services/new/wizard` in the shell the connection wizards share
    (ADR-0017 Decision 1). Four steps: *Identity* (title, name, owner,
    contact, tier, lifecycle, description, tags, links), *Interfaces* (pick
    from the registered connections; one that belongs to another service is
    shown and can be moved, marked as a move), *Dependencies and builds*
    (the services it calls; the build deployed in each environment),
    *Review and create*. Steps 2 and 3 may stay empty. Nothing is written
    before the last step. Create then writes in this order: the service,
    the membership of each picked connection, each build. The membership
    needs the service to exist (Decision 6), so the order is fixed. Each
    write is listed with its result. When one fails the service exists, the
    failed writes are named and can be tried again, and nothing is rolled
    back. The last screen offers the next actions: open the service, upload
    a contract when an `http` interface was picked, create a connection for
    it. Editing a service stays the form that marks what differs from the
    saved record. The path has three segments because `/services/<name>`
    takes every two-segment path and `new` is a legal service name.

### Many services in one file (details of 2026-12-29, phase 6)

Item 22 says what phase 6 adds: an import of a JSON file with a dry run and
no network call. The points below say how.

51. **The file.** `{"kind": "payprobe.services", "version": 1, "services":
    [...]}`, the envelope the message-format export uses. An entry is the
    body of `POST /services`: `name` and the editable fields of Decision 2,
    checked by the same model (`ServiceCreate`), so the form, the wizard
    and a file obey one rule. The file holds nothing else. A top-level key
    outside the three, a `version` above 1 and more than 500 entries refuse
    the file (422). The request limit of the registry (`MAX_BODY_BYTES`,
    1 MiB) applies and is not raised: 500 entries of ordinary length are
    about 100 KB.
52. **What the file does not carry.** No build: Decision 42 gives the build
    routes the only write, and a build is a fact of one environment of one
    installation. No membership: that is a field on the connection
    (Decision 6), a second store, and "all or nothing" would stop being
    true. No address and no secret (Decision 3), no request, no timestamp.
    A key from another answer of the API (`builds`, `connections`,
    `interfaces`, `scenarios`, `created_at`, `updated_at`) refuses its
    entry with a sentence that says where the value belongs.
53. **`POST /services/import` plans; `apply=true` writes.** The body of the
    request is the file. Without `apply` the call is a dry run, as the
    migration routes are (`/admin/migrate/*`), and answers 200 with one row
    per entry: `{index, name, action, changes, problems}` and the counts
    per action. The actions: `create`; `unchanged` (registered with the
    same fields); for a name registered with other fields `conflict`
    (`on_conflict=fail`, the default), `skip` or `replace`; `invalid` with
    the reasons. `changes` names the fields that differ. An error of the
    model is reported by field and message, never with the offending
    input: a link is refused because it carries a password.
54. **All of the file or none of it.** One `conflict` or `invalid` entry
    blocks the batch. With `apply` that is a 409 (conflicts only) or a 422,
    the same list in `detail`, and nothing is written. Otherwise every
    `create` and `replace` is written in one save of `services.json`: one
    revision, so the coverage index is rebuilt once. The write plans again
    under the store's lock. A change since the dry run stops the write
    only when it makes an entry a `conflict` or `invalid`; otherwise the
    rule is applied to the registry as it is at that moment (under
    `replace`, a record somebody edited since the review is overwritten),
    and the answer says what was done. The call carries no precondition on
    the reviewed plan.
55. **Dependencies resolve over the registry and the file.** `depends_on`
    may name an entry later in the file, and two entries may name each
    other: a cycle is legal in the registry (Decision 16) and so in a file.
    The store therefore writes a batch (`ServiceStore.import_services`),
    never a loop over `create`. A name that is in the file twice refuses
    both entries.
56. **An import never deletes, and a replace is a save.** A service the
    file leaves out stays. `replace` writes through the function a save of
    the record uses (`_overwritten`): `builds` and `created_at` are kept,
    and a field the file leaves out goes back to its default, as it would
    in `PUT /services/{name}`. The same call again is a no-op: every entry
    reads `unchanged`.
57. **`GET /export/services` writes the file.** Every service, by name,
    with the editable fields. "Export, edit, import with `replace`" changes
    many records at once, and the file moves a registry to another
    installation. The path is outside `/services/`, where every one-segment
    name is a service's: `export` is a legal service name, as `new` is
    (Decision 50). `POST /services/import` shadows nothing, because no
    `POST /services/{name}` exists; a service named `import` keeps its GET,
    PUT and DELETE, and a test holds both.
58. **Import is a wizard; no tool imports.** "Import" on the Services page
    opens `/services/new/import` in the shared wizard shell, three steps:
    *File* (choose, drop or paste; the rule for a registered name),
    *Review* (the dry run: counts per action, every entry with what
    changes or why it is refused, the rule changeable in place), *Import*
    (one sentence of what is written, then the result and the next action:
    assign connections). "Export" on the list downloads the file. No tool
    in `agent_toolkit.REGISTRY` or the MCP registry names the import
    route: one call writes up to 500 records with no journal entry
    (`mcp-server/tests/test_no_contract_tool.py` gains the check).

### Sub-scenarios are wired (details of 2026-12-30, item 23)

59. **One answer to "which documents does a run build wire".**
    `_wired_documents` in `orchestrator/api/main.py` gives the scenarios of
    the run and, with the setting on, the sub-scenarios under their
    `subflows`. The four passes (`_attach_connections`, `_attach_groups`,
    `_attach_step_environments`, `_attach_message_formats`) call it, so a
    step inside a sub-scenario is wired by the rule of Decision 10 and by no
    second one. It reads one level of the map: `_attach_subflows` fills that
    level transitively and the worker reads no other (`batch_targets`,
    `_run_call_node`). One sub-scenario document hangs under every scenario
    of the run that reaches it, so the function gives each document once. A
    step wired twice would have the connection it was pointed at read as its
    catalog target, and a bare `http` step would end on the ISO 8583 default.
60. **A setting, off by default.** `PAYPROBE_WIRE_SUB_SCENARIOS` (`1`,
    `true` or `yes`), read by the orchestrator at start; the compose files
    pass it with the default `0`. Off, a run is built as before, byte for
    byte. On, a step inside a sub-scenario:
    - dials the connection or the group it picked, and no longer the
      environment's adapter named by its `target`;
    - with no pick, dials the default connection of its type;
    - pinned to another environment, takes that environment's values;
    - naming a message format, packs with it, and the format's wire
      encoding binds the adapter (a format that cannot be read is a 404, two
      encodings on one adapter a 400, as for a scenario's own steps);
    - is health-checked in phase 1 at the host it now dials. A host that
      is down does not mark the calling scenario BLOCKED, because blocking
      reads a scenario's own steps (`scenario_targets`): the scenario runs,
      its `call` step fails and the run is failed, as before the setting;
    - fails with `Unknown adapter` when its pick names nothing. No run read
      these picks before, so one can name a connection deleted since;
    - is counted by the stamp, so the board gets a row and a new sign-off
      lists the service in `provenance.services`. A run that covered one
      service and now covers two no longer names `system_under_test`
      (Decision 45). Stored sign-offs are not hashed again.
    While it is off the orchestrator logs one WARNING per distinct finding:
    the steps of sub-scenarios that keep their catalog target and the
    connection each would dial, with a mark on a pick that names no
    registered connection. `GET /system` reports the state as
    `runtime.sub_scenarios_wired`, and the System panel shows it.
61. **The refusals follow the wiring.** The load refusals for a provider
    connection (ADR-0009) and a database probe (ADR-0012) judge the
    documents `_wired_documents` gives, so a connection picked inside a
    sub-scenario is refused under load like any other. The endpoints of a
    security run are read from the wired documents already (`run_endpoints`
    walks `subflows`), so that connection is compared with the
    authorisation record. The worker is not changed.

### The delete of a connection in use (details of 2026-12-30, item 24)

62. **Each caller a model uses asks before it deletes.** The assistant and
    the agents ask through the tool layer (item 15). The MCP tool
    `delete_connection` reads `GET /connections/{name}/usage` first. One
    answer lets the delete through: the usage of that very connection, with
    an empty `scenarios` list and `total` 0. A connection in use is refused
    with the count and up to five scenario names. An error, a 404, another
    shape or the usage of another name is refused too: the tool fails
    closed. A refusal is a failed tool call that says "nothing was deleted".
    The tool takes the name and no argument that skips the question. The
    name is quoted as one path segment in both calls: unquoted, `sw?x` read
    the usage of `sw` and deleted `sw`. A delete answers `{deleted: name}`.
    The MCP server stays free of `payprobe_common` (its image ships
    `mcp_server` only), so the wording of the refusal is written twice; the
    rule is not, it is the registry's index in both.
63. **The route asks nothing.** `DELETE /connections/{name}` answers 204
    for a connection in use, as before. The assistant's journal reverts a
    created connection through it (`restore_one`, invariant 2): a route
    that refused a connection in use could not take back a connection the
    assistant made once a scenario picked it. A person who saw the list
    deletes through it too. No model reaches the route but through the two
    tools of Decision 62. A script with a token is a person's script and is
    not asked. Two tests pin it: the route's 204, and the revert of a
    create while a scenario picks the connection.
64. **A person is told, then decides.** The Connections page reads the
    usage before it asks. The confirmation gives the count, up to five
    scenarios with how each reaches the connection (a step picks it, through
    a group, as the default of its type) and what follows; the button reads
    "Delete anyway". With no scenario it says so. When the usage cannot be
    read it says that it was not checked, never "unused", and the button
    reads "Delete without the check". **A rename is a delete of the old
    name**: the page writes the new name and deletes the old one, and the
    registry repoints nothing. Before a rename the page asks in the same
    way when a step picks the old name or a group lists it. A scenario that
    reaches the connection only as the default of its type is not asked
    about: the renamed record carries the default flag. Delete acts on the
    stored name, not on a name typed into the form and not saved.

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
| T13 | A contract operation is sent through a named action written on the connection (Decision 32) | The orchestrator merges the contract's operations when it builds a run |
| T14 | The registry keeps what it read from a contract, not the document (Decision 33) | The uploaded file is stored and served back |
| T15 | Deleting a connection keeps its contract (Decision 40) | A cascade |
| T16 | The `http` adapter gains `query` and `body_omit` (Decision 37) | No worker change; optional query parameters cannot be sent and path parameters travel in the body |
| T17 | A service is created in a wizard and edited in the form (Decision 50) | One form for both, or a wizard for both |
| T18 | "Run with dependents" is a flag beside `service` (Decision 47) | The page sends the scenario ids of the impact view |
| T19 | `system_under_test` is filled only when the run covered exactly one service (Decision 45) | The one covered service that has a build, whatever else the run reached |
| T20 | A build is declared for a registered environment only (Decision 43) | Any key, as the override matrix accepts |
| T21 | The file carries service records only (Decision 52) | Membership and builds in the file, so one file registers everything (item 43) |
| T22 | The call is a dry run unless `apply=true` (Decision 53) | A write by default with a `dry_run` flag, as `POST /formats/import` writes |
| T23 | A registered name that differs stops the import by default (Decision 53) | Replace by default, so a file is the source of truth |
| T24 | An export exists, at `GET /export/services` (Decision 57) | No export: the shape is documented and files are written by hand or by a script |
| T25 | Import is a wizard of three steps (Decision 58) | A dialog on the list with one upload button |
| T26 | A replace saves the whole record: a field the file leaves out goes back to its default (Decision 56) | A merge: only the keys an entry carries change |
| T27 | The write applies the rule to the registry as it is then (Decision 54) | A precondition: the write names the reviewed state and is refused when the registry changed |
| T28 | Sub-scenarios are wired behind a setting that is off by default (Decision 60) | On by default with `0` as the way back, as the three older flags are today |
| T29 | With the setting off the load refusals read a scenario's own steps only, as before (Decision 61, item 44) | They read sub-scenario steps always: a load run that starts today could be refused |
| T30 | `DELETE /connections/{name}` asks no usage; the callers ask (Decision 63) | The route answers 409 for a connection in use unless a `force` parameter is sent, which the revert and the page would send |
| T31 | The MCP tool has no argument that skips the question (Decision 62) | A `force` argument on the tool |
| T32 | No setting for the MCP refusal: the way back is a revert of the commit, as for the assistant's guard (item 15) | A flag, off by default |
| T33 | A person may delete or rename a connection in use after seeing who uses it (Decision 64) | The page refuses, as the tools do |
| T34 | A rename that leaves picks behind is asked about, not repointed (Decision 64) | The registry repoints steps and groups when a connection is renamed |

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

### Options for contracts (details of 2026-12-28)

The question: where do an operation's method and path live when a request
made from it is sent.

**Option K: a named action on the connection (chosen).** Adding an
operation writes `actions[name] = {method, path}` on the connection.
Pros: the adapter already sends exactly that; no orchestrator change; Send,
Run, the step editor's pick list and an older orchestrator all work;
deleting the contract breaks nothing. Cons: the registry writes a
connection from a contract; a connection editor left open in another tab
and saved afterwards writes its older `actions` back; an environment
override that carries its own `actions` replaces the generated ones in that
environment.

**Option L: the orchestrator merges the contract at build.** The registry
serves the operations and the run's build adds them to the adapter's
`actions`. Pros: the connection is not written. Cons: one more read on
every run build; an orchestrator from before the change sends a
contract-born request to `POST /`; deleting a contract breaks every request
made from it.

**Option M: the step carries the method and the path.** The action is
`GET /orders/{id}` and the adapter learns to read it. Pros: no connection
write, no contract at run time. Cons: a second way to say what an `http`
action sends; a typed action where Decision 28 says picked; an older worker
sends it as a path with the method guessed from the payload.

| | K named action (chosen) | L merged at build | M in the step |
|---|---|---|---|
| Run path changes | none | one read a run build | adapter parse |
| An older orchestrator or worker | works | sends `POST /` | wrong method |
| Deleting the contract | nothing breaks | requests break | nothing breaks |
| Writes the connection | yes, adds missing actions | no | no |
| Homes of "what is sent" | 1 (the connection) | 2 | 2 |

### Options for phase 5 (details of 2026-12-28)

**How "Run with dependents" starts a run.**

- **Option N: a flag beside `service` (chosen).** `with_dependents` on the
  run request; the orchestrator reads the impact route. Pros: a schedule
  and a workflow resolve the set at each start, so a dependency added later
  is in the next run; the label and the stamp say what was asked. Cons: one
  more key on four entry points.
- **Option O: the page sends the scenario ids.** Pros: no orchestrator
  change. Cons: the set is frozen in the browser; a schedule cannot use it;
  the run looks like an ad-hoc pick of ids.
- **Option P: a second selector `impact_of`.** Pros: one key says it. Cons:
  a fifth selector with its own exclusion rule, for what is the fourth
  selector with one more hop.

**How a service is created in the portal.**

- **Option Q: a wizard to create, the form to edit (chosen).** Pros: the
  first registration is guided through the three things a record needs to
  be useful (who it is, its interfaces, what it calls and which build
  runs); the form keeps its changed-field marks for edits. Cons: two
  screens write a service, so a new field is added in both.
- **Option R: keep the form.** Pros: one screen. Cons: a new service ends
  with a record and no interface; the next actions are found by reading
  the guide.
- **Option S: a wizard for create and edit.** Pros: one screen. Cons: an
  edit of one field walks four steps, and the changed-field marks have no
  place.

### Options for phase 6 (details of 2026-12-29)

**What the file carries.**

- **Option T: service records only (chosen).** Pros: one store, one save,
  so "all or nothing" is true; the entry is the body of `POST /services`
  and needs no second rule; the file holds nothing that differs between
  installations. Cons: after an import the services have no interface;
  the connections are assigned in the assignment panel.
- **Option U: records and membership (`connections` per entry).** Pros:
  one file registers a system with its interfaces. Cons: the membership is
  written on the connection store, a second file: a failure between the
  two writes leaves half an import; a connection that belongs to another
  service needs a rule (move or refuse); `ConnectionStore.upsert` saves a
  whole document, so a one-field write is a new store operation. Kept as
  item 43.
- **Option V: records, membership and builds.** Pros: an installation is
  moved whole. Cons: a build is a fact of one environment; importing it
  would stamp runs with a version nobody declared there.

**What a call does by default.**

- **Option W: a dry run; `apply=true` writes (chosen).** Pros: a call
  made by mistake changes nothing; the page shows the plan before the
  write with the same function. Cons: a script must pass the flag.
- **Option X: write by default, `dry_run=true` plans.** Pros: the shape
  of `POST /formats/import`. Cons: one call with a wrong file and
  `on_conflict=replace` rewrites 500 records.

**Whether an export exists.**

- **Option Y: `GET /export/services` (chosen).** Pros: the product writes
  the file it reads, so nobody learns the shape from a document; bulk
  edits become "export, edit, import". Cons: one more route to keep in
  the masked-read sweep.
- **Option Z: no export.** Pros: nothing to build. Cons: the first file
  is written from the guide by hand, and a registry cannot be copied.

### Options for item 23 (details of 2026-12-30)

- **Option AA: the orchestrator wires sub-scenario documents by the rule it
  has, behind a setting (chosen).** One function says which documents; the
  passes and the refusals read it. Pro: one rule, no worker change, off is
  the old behaviour exactly. Con: two states to hold until the default
  turns.
- **Option AB: the worker resolves the pick when a nested step runs.**
  Pro: the orchestrator's passes stay as they are. Con: the connection must
  still be placed in the run by the orchestrator, and "which connection a
  step reaches" gets a second home, against Decision 10.
- **Option AC: flatten a sub-scenario into its caller at run build.** Pro:
  every step is a scenario's own. Con: step ids, variables passed by the
  `call` node, the call depth limit and the report all change shape.
- **Option AD: wire always, no setting.** Pro: nothing to turn on. Con: it
  moves where existing steps dial on the day of the upgrade, with no way
  back short of the previous image. Change control refuses that.

### Options for item 24 (details of 2026-12-30)

- **Option AE: each caller asks before the route; the route stays
  (chosen).** Pro: the journal revert needs no way around a guard; no
  change for a REST caller; a registry older than the MCP server answers
  the usage read with 404 and the tool refuses. Con: three callers ask (the
  tool layer, the MCP tool, the page); two calls with a gap between them,
  so a scenario saved between the read and the delete is not seen; a script
  with a token is not asked.
- **Option AF: the route answers 409 for a connection in use unless
  `force=true`.** Pro: one place, read and delete under one lock. Con: the
  revert and the page must send `force`, so every caller that matters
  carries the way around; a 409 for every REST caller on the day of the
  upgrade.
- **Option AG: an opt-in guard on the route (`if_unused=true`), sent by the
  MCP tool.** Pro: one place and no change for other callers. Con: a
  registry older than the MCP server ignores the unknown parameter and
  deletes. It fails open where the usage read fails closed.
- **Option AH: take `delete_connection` out of the MCP registry.** Pro:
  nothing to guard. Con: it removes the delete of an unused connection,
  which is harmless, and the assistant's tool stays anyway.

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
  (defect 2). Built in phase 2 for the assistant tool layer, and on
  2026-12-30 for the MCP tool and the Connections page (Decisions 62 to 64).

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

**Details of 2026-12-28 (contracts)**

- Easier: a service with an API description gets its collection in one
  upload and one click, and the page says which operations nothing calls.
- Easier: the scenario editor and the request editor pick an `http` action
  from the same list, with the contract's summary beside it.
- Harder: what an `http` action sends is now read by two callers, the
  adapter and the coverage view. Both call
  `payprobe_common/http_actions.py`; a change to one rule there holds for
  both, and a second copy would make coverage lie.
- Harder: "Add" writes on the connection. A connection editor that was
  open before the add and is saved after it writes its older `actions`
  back. A request then names an action the connection does not hold and
  would be sent to the base URL. The contract panel reports it and
  repairs it without creating a second request; nothing prevents it.
  Revisit: let the connection save merge `actions` instead of replacing
  them, or refuse a save that drops an action a request uses.
- Harder: an `http` action has two more keys (`query`, `body_omit`). A
  worker image from before this change ignores them: registry and workers
  are upgraded together, workers first.
- Revisit: the view reads the connection's base `actions`. An environment
  override that carries its own `actions` is not compared.
- Revisit: steps reached through a `call` sub-scenario are not counted as
  covering an operation. The contract view reads a scenario's own steps;
  item 23 changed the run, not that view.
- Revisit: `contracts.json` is one file, rewritten on every upload and
  delete, and held in memory. A stored contract of 2 000 operations is
  about 1 MB. When an installation holds hundreds of large contracts it
  moves to a row per contract.
- Revisit: who may upload. Today any authenticated caller, like every
  other registry write (assessment item 9).

**Details of 2026-12-28 (builds, impact, the wizard)**

- Easier: a sign-off names the services its run covered and the build of
  each, with who declared it and when.
- Easier: after a deploy the board stops saying "passed" for a build it
  never saw. The environment is marked "not tested yet" until a run
  finishes there.
- Easier: "this service changed, what do I run" is one button and one
  request, `{service, with_dependents: true}`.
- Easier: a new service is registered with its connections, dependencies
  and builds in one guided flow.
- Harder: a declared build is a statement, not a measurement. A pipeline
  that declares the wrong version puts the wrong version in a signed
  record. The page and the sign-off say "declared by" and never
  "verified".
- Harder: the stamp of a run has five keys an entry. A stamp written
  before phase 5 has three; every reader takes the missing ones as null.
- Harder: the sign-off hash now covers `services`. Two sign-offs of one run
  differ in hash when one was frozen before the upgrade and one after.
  Stored sign-offs are not touched.
- Harder: a run start with a covered service costs one more registry read
  (`GET /services`, 6 ms for 200 services, measured in process on
  2026-12-28). It is not on any message path.
- Harder: the wizard writes several documents and has no transaction. A
  failed write leaves a service that exists with less than was asked. The
  last step lists every write with its result and retries the rest.
- Harder: rollback of the registry to a version before phase 5 loses
  builds on the next save of a service, because that version rewrites the
  document from the form's fields. Roll the portal back with it.
- Revisit: `builds` is declared per environment name. An installation
  where one environment hosts two deployments of a service (blue and
  green) cannot say which one a run reached.
- Revisit: a build read from the system itself (a version endpoint, a
  header) instead of a declaration, as a check of the declared value.
- Revisit: impact follows `depends_on` only. A dependency that exists in
  traffic and that nobody recorded is not found; the network canvas knows
  some of them.
- Revisit: the status board reads the judged build through a join on the
  run. When the run record is deleted the row reads `build: null`, and a
  declared build then reads "not tested yet". That is the safe side; a
  stored column would keep the value.

**Details of 2026-12-29 (bulk registration)**

- Easier: an installation with hundreds of systems is registered from one
  file, reviewed before it is written. The same file is a bulk edit and a
  copy of the registry.
- Easier: a wrong file costs nothing. The dry run is the default, one bad
  entry stops everything, and the second call with the same file is a
  no-op.
- Harder: one call writes up to 500 records and no role is checked: every
  signed-in user and every token can import, as every one can edit a
  service (Decision 4). `on_conflict=replace` with a wrong file rewrites
  every record it names. The builds and the memberships are kept; the
  earlier values of the fields are not, and no journal records them.
- Harder: `replace` puts a field the file leaves out back to its default.
  A file written by hand with only `name` and `owner` clears the tags, the
  links and the dependencies of a registered service. The review names
  the fields that change.
- Harder: the entry is held to the model of the release that reads it. A
  file exported by a newer release with a field this one does not know is
  refused entry by entry; `version` is raised only when the envelope
  changes.
- Harder: after an import the services have no interface until the
  connections are assigned by hand.
- Harder: the review and the write are two calls. Under `replace` a record
  somebody edited in between is overwritten, and under `skip` a name
  somebody registered in between is kept; neither stops the write. The
  answer lists every entry with what was done, and the page names the
  entries that were handled differently than the review showed.
- Harder: an export has no bound and an import takes 500 entries and
  1 MiB. A larger registry is exported whole and imported in parts cut by
  hand, dependencies first. A dependency cycle across two parts is refused
  in both: import one side without the edge, then the full entries with
  `replace`.
- Revisit: a precondition on the write (the store revision of the review,
  refused on mismatch), if imports by several people at once become real.
- Revisit: membership by file (item 43), when an installation is too
  large for the assignment panel.
- Revisit: a role on the import, with server-side roles (assessment
  item 9).

**Details of 2026-12-30 (sub-scenarios wired, item 23)**

- Easier: with the setting on, a step runs against the connection the
  editor shows, whether it sits in a scenario or in a sub-scenario. `via
  call` is then what a run delivers, and a run by service files a result
  for a service that is covered only through a call.
- Easier: an operator sees what the setting would change before he sets
  it. The WARNING names each step, the adapter it dials today and the
  connection it would dial.
- Harder: two behaviours exist until the default turns (item 45). Every
  sentence about `via call` has to say which one it describes.
- Harder: with the setting on, the wiring writes into a sub-scenario
  document that several scenarios of the run share. A new pass over the
  steps of a run takes its documents from `_wired_documents`; a loop of its
  own over `subflows` wires a step twice.
- Harder: turning it on can change a result. A sub-scenario step moves to
  another host, a step with a stale pick fails, a format that cannot be
  read stops the run, and a new sign-off lists more services.
- Revisit: the default (item 45), after the owner's run.
- Revisit: the load refusals while the setting is off (item 44).

**Out of scope here:**

- Membership, builds, connections, requests and scenarios in the services
  file. Scenarios and formats have their own export.
- CSV, YAML and a fetch of the file from a URL.
- A partial import: the entries that pass, written without the ones that
  fail.
- Deleting the services a file does not name (a sync).

- Verifying a declared build against the running system.
- A wizard for editing a service. Editing stays the form.
- Rolling back the writes of the New service wizard.
- Generating a mock or a simulator from a contract, and validating an
  answer against the contract's response schema.
- Header, cookie and multipart parts of an operation.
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
      did not cover; item 24 closed it on 2026-12-30.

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

Details decided 2026-12-28 (Decisions 32 to 41). Items 19, 20 and 30 to 33
built the same day on `feat/adr-0022-contracts`, merged as PR #34. Verified on the
build day: scenario-service 578 passed (532 before), worker 1069 passed and
12 skipped (1064 before; `test_socket_registry` failed in the full run and
passes alone most times, the timing flake `main` has), orchestrator with
report_service 816 (815 before), mcp-server 195 (192 before),
payprobe-assistant 73, agent-hub 275; `ruff check` clean on the worker
(`black --check` names `tests/test_mcp_adapter.py` with the local black
25.1.0, on clean `main` too; the file is not touched); portal production
build exit 0 with the 11 warnings `main` has, `prettier --check` clean, 59
specs of the three model files pass, the 4 golden-path e2e tests pass
against the dev server. A headless click-through against a scratch
stack (registry and orchestrator from source, a local HTTP server that
answers with what it received): upload refused (Swagger 2) and accepted,
Add one, Add the rest, three requests sent for real and read on the server
(`GET /v1/orders/o-7?expand=lines` with no body, `PUT
/v1/orders/o-7?dry_run=true` with the body `{"note": ...}`, a form body),
replace with a newer file, delete, the scenario editor's action list, a
registry without the fields, 1180 px and the dark theme, no console error.
A second pass after the review: the base-URL warning, the state "In a
scenario", a connection saved without its added actions (the red block, a
request then really sent as `POST /` to the base URL, the repair), and the
scenario editor with the actions call failing (it falls back to the
catalog, no error).
Measured the same day on an Apple M2, Python 3.13.2, in-memory stores,
in-process client: with 20 contracts of 500 operations and 2 000 requests,
`GET /services` takes 13.8 ms (median of 15), `GET /services/{name}` 4.9 ms,
`GET /connections/{name}/contract` 5.1 ms; reading a 1.7 MB JSON document
of 2 000 operations takes 48 ms and a 0.6 MB YAML one 186 ms. Not measured:
PostgreSQL as the scenario store. The host click-through is owed.

19. [x] Contract store keyed by connection, OpenAPI 3 upload, the 2 MiB
    bound, operations parser (`api/contract_store.py`,
    `api/contract_openapi.py`, `api/contract_routes.py`; 46 tests in
    `scenario-service/tests/test_contracts.py`).
    *Found while implementing:*
    - **Defect found by a mutation check, fixed:** the service refuses
      every request above `MAX_BODY_BYTES` (1 MiB) by its `Content-Length`,
      and nginx refuses above its default of 1 MB, so a contract between
      1 and 2 MiB never reached the route. The upload route now has its
      own limit in the middleware (`_body_limit`), and the four nginx
      files (three under `infra/nginx/`, one under `deploy/nginx/`) set
      `client_max_body_size 3m` on `/api/scenarios/`. Two tests:
      a 1.4 MiB contract is read while the same bytes on another route are
      a 413, and a chunked body with no `Content-Length` is stopped by the
      route at the bound.
    - The middleware trusts `Content-Length`. A chunked body sent straight
      to port 8000 is not bounded on the other routes; behind nginx it is.
      So on `main` before this ADR; not changed here.
    - The store refuses to load a file with a newer format marker or one
      it cannot read, and never overwrites it. The registry then does not
      start and the error names the file, as with `services.json`.
    - `changes` compares a signature of the action, the parameters, the
      body kind and the documented answers, so a new description alone is
      not a change.
    - A wrong `project_id` is a 404 before anything is written.
    - A sample is bounded: depth 6 and 300 nodes an operation.
20. [x] Operation coverage in the service view; operation pick list in the
    `http` step editor (`api/contract_view.py`, `ServiceCoverage.
    steps_by_connection`, `InterfaceContract`, `operations` and
    `operations_covered` on the list summary).
    *Found while implementing:*
    - The pick list is `GET /connections/{name}/actions`, the list phase 3
      built: a connection's own action now carries `operation`, `summary`
      and `sample` when the contract describes it. The scenario editor
      reads it for the connection a step picks and shows the connection's
      actions above the catalog's. A step on the type default (no pick)
      still sees the catalog only.
    - An operation is matched to an existing action of any name with the
      same method and path, so a connection that was written by hand
      before the upload shows as covered without a rename.
    - The view lists the connection's actions that match no operation,
      with the number of steps that use each: after a replace, an
      operation the newer file dropped shows there.
    - **Found on review:** a step whose action name the connection does
      not hold is sent by the adapter to the base URL (`POST /` or
      `GET /`). "Add" makes that state reachable: a connection saved from
      an editor opened before the add loses the actions. The view reports
      such names as `lost_actions` with what would be sent, the requests
      and the operation that writes the action again; the panel shows them
      in a red block with "Write the actions again". Two tests.
30. [x] The two keys of an `http` action (Decision 37):
    `payprobe_common/http_actions.py` (`resolve_action`, `template_key`,
    `query_and_body`), called by `worker/adapters/http/adapter.py` and by
    the coverage view. Five tests in `worker/tests/test_http_adapter.py`,
    one of them a real exchange on a loopback socket.
    *Found while implementing:*
    - A write whose `body_omit` leaves nothing is sent with no body.
    - **Defect found on review, fixed:** a value sent as a query parameter
      travels in the URL, and the HTTP client logs every request line with
      the whole URL at INFO. The log filter masked only card numbers that
      pass the Luhn check, so `cvv=` or `api_key=` in a query was printed
      in clear by a load worker or a flow host (they log at INFO). So on
      `main` for an `http` node's `queryParameters`; `query` makes it
      routine. The filter now redacts the query of every URL in a line by
      parameter name (`redact.redact_log_text`, in the one redactor).
      Pinned by `test_the_log_filter_redacts_the_query_of_a_url_by_parameter_name`
      and by a Send against a loopback server
      (`test_a_value_sent_as_a_query_parameter_is_kept_nowhere_in_clear`).
    - The echoed request of an `http` step now carries `query`, the
      parameters that were sent, so a Send shows them. It passes the one
      redactor by parameter name. A parameter that an `authentication` of
      the query kind adds is not echoed.
    - Not covered: a secret written into the path itself
      (`/tokens/${request.token}`) is in the logged URL in clear, as before.
      Only card numbers are masked in a path.
31. [x] Portal: the contract panel of a connection
    (`services/service-contract.component.ts`, `contract.models.ts`,
    `contracts.service.ts`) at `/services/<name>?contract=<connection>`:
    upload, replace, delete, the coverage meter, the server-path note,
    filter and state, operations grouped by tag, Add, Add all, the
    actions outside the contract. The contract chip on the Requests
    section, the contract line on the interface row, the counts on the
    list. The request editor inserts the contract's sample.
    *Found while implementing:*
    - A refused file stays on the page with the reason until the next
      file; a toast alone was gone before it was read.
    - "Add all" sends calls of 200 and shows the progress.
    - A registry from before this phase sends no `contract` field: the
      page then shows no contract control.
    - Not on the page: an orphan contract (Decision 40) is listed and
      deleted through the API only. A connection that belongs to no
      service has no contract control, because the panel lives on the
      Services page.
32. [x] The masked-read sweep uploads a contract with a canary in a server
    URL, in a secret-named example and in a security scheme, and reads
    both GET routes; `mcp-server/tests/test_no_contract_tool.py` holds
    that no tool in either registry uploads, deletes or adds (Decision
    41). The descriptions of `list_services` and `get_service` name the
    counts; the generated MCP catalog did not change.
33. [x] Docs: `docs/services.md`, ATLAS, `CLAUDE.md`, the skills, the
    scenario-service README, the page guide and the Docs card.
21. [ ] gRPC, ISO 8583 and Avro kinds (Decision 19). Not started. The
    record, the store and the view are neutral (`kind`), and the page
    shows a contract control on `http` connections only. What each kind
    needs: an operations reader (gRPC: the methods of the descriptors the
    adapter loads; ISO 8583: the message types of the bound format; Avro:
    the subjects of the connection's topics) and a rule that maps a step
    to an operation the way `template_key` does for `http`. None of the
    three needs an upload: the source is already registered.

### Phase 5 (was phase 3): dependencies and builds (M)

Details decided 2026-12-28 (Decisions 42 to 50). Items 16 to 18 and 34 to
38 built the same day, merged as PR #35. Verified on the
build day, per package from `packages/`: scenario-service 603 passed (578
before), orchestrator with report_service 845 (816 before), mcp-server 198
(195 before), payprobe-assistant 73, agent-hub 276 (275 before, on a
throwaway PostgreSQL), worker 1070 passed and 12 skipped (no worker file
changed; `ruff check` clean); portal production build exit 0 with the 11
warnings `main` has, `prettier --check` clean, model specs 82 passed
(service models 23, wizard model 11, wizard shell 4, request models 22,
contract models 22), run with a node shim because the portal has no test
runner. Ten mutations of the new guards were each caught by a test: a
record save that drops the builds, an identical build written again, a
build for an unregistered environment, `with_dependents` without
`service`, a fall back to the service alone, two services naming a system
under test (this one survived first and got a test), a build the last run
did not judge read as tested, a retry that repeats finished writes,
members written before the service, any text taken from `?service=`.
Clicked through headless (Chrome, 1440 and 1180 px, light and dark)
against a scratch registry and orchestrator with a real HTTP target: the
wizard end to end with one write failed on purpose and retried, and
with the first write refused (nothing created, back to the steps, then
created), a real run with dependents, its stamp, the board, a certify and
the sign-off page, a newer build declared and marked not tested, a build
refused by the form and a build cleared, a service with a build edited
and saved (the build stays), the page against a registry and an
orchestrator without the new fields. Measured in process
on the same day, on the development Mac, with 200 services, 400
connections and 1 000 one-step scenarios: the impact route 3.2 ms median
for 63 services and 315 scenarios, `GET /services` 6 ms median. Not done:
the host click-through against the running stack.

16. [x] `GET /services/{name}/impact` (`service_routes.impact`, Decision
    46) and "Run with dependents": `CreateRunRequest.with_dependents`,
    `_service_scenario_ids(name, with_dependents)` in
    `orchestrator/api/main.py`, the block "If this service changes" on the
    page (`services/service-impact.component.ts`), the run control with
    the flag (`service-run.component.ts`).
    *Found while implementing:*
    - The run answer echoes the flag (`CreateRunResponse.with_dependents`).
      An orchestrator from before this phase ignores the unknown key and
      starts the service alone. The page reads the echo: without it, it
      stays on the service and says the run is narrower than asked, with a
      link to it.
    - An impact row carries the `direct` / `via call` mark. The block
      says how many scenarios reach the set only through a call node,
      because a run does not wire those steps yet (item 23).
    - A dependent with no request and no scenario is named in a warning:
      the run says nothing about it. A retired dependent is not named.
    - A negative `depth` is a 400. `depth=0` is the service alone.
    - The impact route is in the masked-read sweep
      (`test_secrets_masked.py`). It returns names and counts only.
17. [x] `PUT` and `DELETE /services/{name}/builds/{environment}`
    (`service_store.set_build`, `delete_build`, Decisions 42 and 43) and
    the Builds panel (`services/service-builds.component.ts`): per
    environment the declared build, the build the last run judged and the
    state, a form, and the pipeline call.
    *Found while implementing:*
    - `ServiceStore.update` rebuilt the document from the draft. It would
      have dropped `builds` on every save of the form. It now keeps the
      stored key, and a test holds it.
    - The clear control stays on a build whose environment is not
      registered any more, marked "not registered". The edit control does
      not: the registry would refuse the write.
    - A registry from before this phase sends no `builds` key. The panel
      then says so and offers no form.
    - `set_by` is `sub`, else `email`, else `unknown`. In a dev stack it
      reads `dev`.
34. [x] The stamp and the board (Decisions 44 and 48):
    `_declared_builds` and `_service_stamp` in `orchestrator/api/main.py`,
    `service_status` with the judged build in `run_store.py`, the dashed
    chip "not tested" in `service-status.component.ts`.
    *Found while implementing:*
    - The registry is read only when the run covers a service and names a
      registry environment. A run that reaches no registered service
      costs nothing more.
    - A board row from a run before this phase, and a row whose run
      record was deleted, read `build: null`. A declared build then reads
      "not tested yet", never "tested".
    - An orchestrator from before this phase sends no `build` on a row.
      The panel then shows the state "Unknown" for a declared build, and
      the chip is not marked, instead of guessing.
18. [x] `provenance()` gains `services` and fills `system_under_test`
    (Decision 45, `report_service/provenance.py`); the certification HTML
    has a "Services covered" row (`generators.py`); the sign-off page
    lists the services as chips that open each service
    (`run-monitor/run-signoff.component.ts`).
    *Found while implementing:*
    - Nothing in the code hashes a stored sign-off again, and no test
      pins a hash value. A test reads a sign-off stored without the key
      through `GET /signoffs/{id}` and its HTML and compares the hash.
    - A certify of a run that reached two services, one with a build,
      names no system under test. Verified against a real run.
    - `version`, `source` and `set_by` are free text from any caller of
      the build route and are printed in the certification HTML. All are
      escaped and a source is never a link; a test holds it with markup
      in each.
    - Release-visible change (change control): the content of new
      sign-offs grows by one key. Gate semantics, the verdict and the
      immutability of ADR-0003 are unchanged.
35. [x] The other entry points carry the flag (Decision 47): a schedule
    stores it with the request and is refused at creation without
    `service`; the MCP tool `run_scenario` has `with_dependents`; a
    workflow `run` node accepts the key beside `service` and refuses it
    alone or with a value that is not a boolean
    (`agent-hub/agent_hub/runs.py`).
36. [x] The New service wizard (Decision 50):
    `services/service-wizard.component.ts`, `.model.ts`, `.scss`, the
    route `services/new/wizard`. The shell of ADR-0017 gains three inputs
    with defaults that keep the connection wizards as they are:
    `backLink`, `backLabel`, `locked`.
    *Found while implementing:*
    - The last step freezes the plan when Create is pressed. A retry runs
      the writes that are not done, in the same order.
    - A membership is a save of the whole connection. Each pass of writes
      reads the connections from the registry once, just before its first
      membership (`ConnectionsService.fresh`), so it does not write back a
      copy the page loaded minutes earlier and undo an action added since.
      The window between that read and the write stays, as on every
      connection save.
    - While the writes run and afterwards the steps are locked: going
      back would edit a service that already exists.
    - When the first write fails nothing exists. The screen then offers
      "Back to the steps".
    - The review lists the identity and what the service depends on. The
      connections and the builds are in the list of writes.
    - The last screen offers four next actions, each only when it can
      work: open the service, upload a contract (an `http` interface was
      assigned), write a request (an interface was assigned), create a
      connection. The last one opens the type picker with the service
      carried: the four connection wizards and the full editor start with
      the Service field set (`serviceFromUrl` in `wizard.model.ts`, the
      query `?service=<name>&new=1` on `/connections`).
    - The build step lists every registered environment, the bundled
      ones too. With none registered it says so and the step stays empty.
    - `service-form.component.ts` is now the edit form only.
37. [x] No tool for models declares a build (Decision 49):
    `mcp-server/tests/test_no_contract_tool.py` holds that no tool layer
    names the build route and no registered tool has "build" in its name
    except the two ISO 8583 encoders. The descriptions of `get_service`
    (both registries) name `builds` and the judged `build`. The generated
    MCP catalog did not change.
38. [x] Docs: `docs/services.md`, ATLAS, `CLAUDE.md`, the README, the
    skills, ADR-0003, the page guide and the Docs card.

### Phase 6 (was phase 5): bulk registration (S)

Details decided 2026-12-29 (Decisions 51 to 58). Items 22 and 39 to 42
built the same day, merged as PR #36. Verified on the
build day, per package from `packages/`: scenario-service 638 passed (603
before), mcp-server 201 (198 before); no other backend package changed.
Portal: production build exit 0 with the 11 warnings `main` has,
`prettier --check` clean, model specs 97 passed under a scratch runner
(15 new), golden paths 4 of 4, a headless click-through in Chrome against
a scratch registry.
Ten mutations of the store and the file reader and three of the page's
model were each caught by a test. Cost, in process on an Apple M2,
2026-12-29, file-backed store, a file of 500 services (97 KB): dry run
6 ms, apply 8 ms with the save, dry run against the full registry 10 ms,
export 3 ms. Not done: the owner's click-through on the running stack.

22. [x] `POST /services/import` for a JSON file, with a dry run that lists
    what would be created; no network call.
    - `scenario-service/api/service_import.py`: the envelope, the entry
      check through `ServiceCreate`, the plan (`run_import`) and
      `export_document`. `ServiceStore.import_services` checks the batch
      and writes it in one save.
    - *Found while implementing:* `create()` checks `depends_on` against
      what is registered, so a loop over it cannot import two entries that
      name each other, and stops half way on the first bad entry. The
      store got a batch write.
    - *Found while implementing:* a replace is the same write as a save of
      the record, and phase 5 had fixed that save to keep the builds. Both
      now write through one function (`_overwritten`), so a later change
      cannot fix one and miss the other.
    - *Found while implementing:* pydantic reports the offending input
      with an error. For a link refused because it carries a password that
      is the password. The reader drops the input and the test sends a
      canary.
    - *Found while implementing:* an entry that breaks the model is not
      checked for its dependencies in the same pass. After the file is
      corrected the next dry run reports them.
39. [x] `GET /export/services` (Decision 57), in the masked-read sweep. A
    test creates services named `import` and `export` and reads, saves and
    deletes them.
40. [x] Tests: `scenario-service/tests/test_service_import.py` (35): dry
    run writes nothing, apply is one save, the dry run equals the apply, a
    cycle in a file, one bad entry blocks, the three rules for a
    registered name, replace keeps builds, a change between the dry run
    and the write, the envelope, the bounds, the canary, the round trip of
    an export. `mcp-server`: no tool layer names
    the import route (3).
41. [x] Portal: the import wizard at `/services/new/import`
    (`service-import.component.ts`, the pure rules in
    `service-import.model.ts` with 15 specs), Import and Export on the
    Services page, `/services?assign=1` opens the assignment panel, two
    icons (`upload`, `download`), the page guide and the Docs card.
    - *Found while implementing:* a registry from before this phase
      answers 405 to the import (the path is then only a service's name)
      and 404 to the export. The page says "older than the import".
    - *Found while implementing:* the write can meet a registry that
      changed since the review. When the change makes an entry a conflict
      or refuses it, the page goes back to the review with the new plan
      and says that nothing was written. When it does not (rule `replace`
      or `skip`), the write goes through, and the result names every entry
      that was handled differently than the review showed.
42. [x] Docs: `docs/services.md`, ATLAS, `CLAUDE.md`, the skill
    `payprobe-run-and-operate`, the page guide.

### Open, not assigned to a phase

43. [ ] Membership by file (Option U): an entry names its connections and
    the import sets `service` on each. It needs a one-field write on the
    connection store, a rule for a connection that belongs to another
    service, and an answer to a failure between the two stores. The
    owner's decision; until then the assignment panel assigns.
44. [ ] With `PAYPROBE_WIRE_SUB_SCENARIOS` off, the load refusals of
    ADR-0009 and ADR-0012 do not read the steps of a sub-scenario. A
    database probe or a provider adapter that the environment defines under
    a sub-scenario step's own `target` is dialled at the target TPS and not
    refused. It was so before item 23. Reading those steps always would
    refuse load runs that start today, so it is the owner's decision (T29);
    turning the setting on closes it.
45. [ ] Turn `PAYPROBE_WIRE_SUB_SCENARIOS` on by default, after a run in
    the owner's environment with the setting on and the WARNING lines read.
    Then `0` stays as the way back, as for the three older flags, and the
    "forecast only" wording for `via call` goes.

46. [ ] Quote path arguments in the MCP tools. About 140 URLs in
    `mcp_server/tools.py` take an id or a name unquoted, so `?` or `#` in an
    argument cuts the path and the call reads or writes another record.
    `delete_connection` and a few others quote already. (S)
47. [ ] Decide whether the usage of a connection names what is not a
    scenario: the participant groups that list it, the participant flows
    whose trigger names it, the networks built from those, the connections
    that inherit from it (`extends`). Today the three callers of Decisions
    62 and 64 ask about scenarios only. (M)
23. [x] Wire the steps of `call` sub-scenarios (defect 3): the four
    `_attach_*` passes walk `subflows` too. It changes where existing
    sub-scenario steps dial, so it needs the owner's decision and a flag
    with the default off (change control, reversibility). Until then the
    index's `via call` is a forecast only.
    Built 2026-12-30 on the owner's "fix the call sub-scenarios finding",
    merged as PR #37 (Decisions 59 to 61):
    `_WIRE_SUB_SCENARIOS`, `_wired_documents` and `_note_unwired_sub_steps`
    in `orchestrator/api/main.py`, the setting in the four compose files,
    `sub_scenarios_wired` on `GET /system` and a row on the System panel,
    `orchestrator/tests/test_sub_scenario_wiring.py` (27 tests) and one test
    each in `test_service_runs.py`, `test_service_registry_wiring.py` and
    `test_security_api.py`. Verified that day, from `packages/`:
    orchestrator and report_service 875 passed (845 before); 17 mutation
    checks on the new lines, all caught (one survived first and got a
    stronger test); a scratch registry and a scratch
    orchestrator from the branch with two ISO 8583 listeners on loopback:
    off, the step of the sub-scenario sent to the environment's adapter, the
    stamp was `{}` and the board empty; on, it sent to the connection it
    picked, the stamp named the service, the board got its row, a run by
    service ran both scenarios green, and a load run through the caller
    sent to the picked connection. No worker file changed.
    - *Found while implementing.* The same sub-scenario document hangs
      under every scenario of a run. Wired once per scenario, a step lost
      its catalog target on the second pass and a bare `http` step ended on
      the ISO 8583 default. `_wired_documents` gives each document once;
      `test_a_sub_scenario_shared_by_many_scenarios_is_wired_once` holds it.
    - *Found while implementing.* The load refusals read a scenario's own
      steps only. With sub-scenarios wired, a provider connection picked
      inside one would have been dialled under load. They read the wired
      documents now. The same reading is missing while the setting is off
      (item 44).
    - *Found while implementing.* A security run already reads its
      endpoints from the wired documents, sub-scenarios included. With the
      setting on, a connection picked inside a sub-scenario that is not on
      the record refuses the start (403); a test holds it.
    - *Found while implementing.* A pick inside a sub-scenario that names
      nothing registered was never read. Wired, that step fails with
      `Unknown adapter`. The WARNING marks such a pick, and a test holds
      the outcome.
    - *Found while implementing.* Nothing told an operator what the setting
      would change in his own registry. While it is off, the orchestrator
      logs one WARNING per distinct finding with the step, the adapter it
      dials and the connection it would dial.
    - The index's `via call` is delivered by a run when the setting is on.
      It stays a forecast only while it is off, and the page says both.
24. [x] The delete of a connection in use outside the assistant (defect 4,
    Decisions 62 to 64). Built 2026-12-30 on the branch
    `fix/adr-0022-connection-delete-guard`: the MCP tool `delete_connection`
    asks `/connections/{name}/usage` first and refuses
    (`mcp_server/tools.py`, `mcp-server/tests/test_delete_connection_guard.py`);
    the Connections page shows who uses a connection before a delete and a
    rename (`connections/connection-usage.model.ts`, the shared confirm
    dialog lists lines); the route stays as it is, pinned by
    `test_the_delete_route_asks_no_usage_by_decision` and
    `test_reverting_a_created_connection_deletes_it_while_a_scenario_picks_it`.
    *Found while implementing:*
    - The MCP tool put the name into the URL unquoted. `delete_connection`
      with `sw?x` deleted `sw`. This tool quotes the name now; the other
      tools of `mcp_server/tools.py` do not (item 46).
    - The portal renames by writing the new name and deleting the old one.
      Nothing repointed or warned: steps that picked the old name failed at
      the next run with `Unknown adapter`. The page asks first now
      (Decision 64). A rename through the API is two calls and is not asked.
    - The page's Delete button sent the name typed into the form (read in
      the code of `remove`, not reproduced on `main`). An unsaved new name
      asked for a record that does not exist; a name that matched another
      stored connection would have deleted that one, after a confirmation
      that named it. The button acts on the stored name now.
    - The usage of an unknown connection is a 404, not an empty list, so a
      mistyped name is refused and never read as "unused". A test holds it.
    - The usage lists scenarios. A participant group that lists the
      connection, a participant flow whose trigger names it and a
      connection that inherits from it (`extends`) are not in the answer
      (item 47). The page says "No scenario uses it".
    - No other code deletes a connection: `ConnectionStore.delete` is called
      by the route and by the tool layer's backend, `ConnectionStore.rename`
      by nothing, and the portal sends the DELETE from the two places that
      ask now.
