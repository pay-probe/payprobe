# The service registry

A **service** is a system your organisation owns and tests: a switch, an issuer
host, a fraud API, an HSM farm. The registry answers three questions: what
exists and who owns it, how PayProbe reaches it in each environment, and which
scenarios cover it. A fourth follows from them: what the last run said about
it in each environment. A service is also a **collection**: the requests you
can send it, each one call with its checks. An OpenAPI file fills that
collection and shows which operations nothing calls. Decision record:
ADR-0022. This page describes phases 1 to 3 (built 2026-12-27), the
OpenAPI part of phase 4 and phase 5: builds, impact and the New service
wizard (both built 2026-12-28), and phase 6: many services from one file
(built 2026-12-29).

## The model in four lines

| Thing | Holds | Home |
|---|---|---|
| Service | Who the system is: `title`, `description`, `owner`, `contact`, `tier`, `lifecycle`, `tags`, `links`, `depends_on` | `services.json` in scenario-service |
| Membership | One field, `service`, on the connection | The connection record |
| Interfaces of a service | The connections that name it, with their address per environment | Derived on every read |
| Scenarios that cover a service | The scenarios with a step that uses one of those connections | Derived, cached in the process |
| Requests of a service | The covering scenarios with exactly one step, an action step | Derived: a mark on the row above. No record of its own |
| Contract of a connection | What an uploaded OpenAPI 3 file says the API offers: its operations. A reference to compare with, never what is sent | `contracts.json` in scenario-service, keyed by connection name |
| Build of a service | What someone declared is deployed in one environment: `{version, source, set_by, set_at}` | `builds` on the service record, written by the build routes only |
| Services a run reached | `services` on the run: `{service: {scenario_ids, build, source, set_by, set_at}}` | The run record in the orchestrator (`runs.services`) |
| Last result of a service | One row per service and environment | `service_status` in the run database |

A service holds no host, no port and no secret. A connection belongs to one
service at most. Nothing ships installed: a fresh installation has no service.

## Register a system

Open **Services** in the menu and press **New service**. A guided setup of
four steps opens at `/services/new/wizard`. Nothing is saved before the last
step; leaving earlier leaves nothing behind.

| Step | What you give | May stay empty |
|---|---|---|
| 1. Identity | Title, name, owner, contact, tier, lifecycle, description, tags, links. The name is suggested from the title (`Card switch` gives `card-switch`). It is the key that connections refer to and cannot be changed after creation; the title can | no: the name is needed |
| 2. Interfaces | The registered connections that reach the system. The list starts with the ones that belong to no service. A connection of another service can be picked and is marked as a move | yes |
| 3. Dependencies and builds | The registered services this one calls, and the build deployed in each environment | yes |
| 4. Review and create | Reads back the identity and lists every write | |

**Create the service** writes in a fixed order: the service, then the
membership of each picked connection, then each build. The service comes
first because a connection can only name a service that exists. Each write
is shown with its result. When one fails, the writes before it stay, the
failed one is named with the registry's reason, and **Try the rest again**
runs only what is not done. Nothing is rolled back. When the first write
fails, nothing exists and **Back to the steps** returns to the form.

The last screen offers what the registry can do next: open the service,
upload a contract (when an `http` interface was assigned), write a request
(when an interface was assigned), create a connection. The connection link
opens the type picker with the service carried, so the wizard or editor
you pick starts with its Service field set.

Editing a service is a form, not a wizard: **Edit** on the service marks
the fields that differ from the saved record.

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

## Register many systems: import and export

**Services → Import** registers many services from one JSON file. It opens
a guided setup at `/services/new/import`. Nothing is written before
**Import** on the last step, and Import writes all of the file or none of
it.

The file:

```json
{
  "kind": "payprobe.services",
  "version": 1,
  "services": [
    {
      "name": "card-switch",
      "title": "Card switch",
      "owner": "Switching team",
      "tier": "critical",
      "depends_on": ["hsm"]
    },
    { "name": "hsm", "title": "HSM", "tier": "critical" }
  ]
}
```

An entry is the body of `POST /services`: `name` and the fields of the
table above, with the same bounds. Only `name` is required. `depends_on`
may name a service of the same file, in any order, or a registered one;
two entries may name each other. The file holds nothing else: no build, no
connection, no address, no secret. A file takes 500 entries and 1 MiB at
most (`MAX_BODY_BYTES`).

| Step | What happens |
|---|---|
| 1. File | Choose the file, drop it or paste its text. Pick what happens to a name that is registered with other fields. The browser refuses a file that is not JSON, is another kind of file or is too large, before anything is sent |
| 2. Review | The registry's dry run: the counts per action and every entry with what would change or why it is refused. Nothing is written. The rule for registered names can be changed here; the plan is read again |
| 3. Import | One sentence says what is written. **Import** writes it, lists the created and the replaced services, and offers **Assign connections** |

What the registry does with an entry:

| Action | On the page | Meaning |
|---|---|---|
| `create` | New | The name is not registered. The import creates it |
| `unchanged` | Same | Registered with the same fields. Nothing to do, under every rule |
| `conflict` | Conflict | Registered with other fields, and the rule is `fail` (the default). It blocks the import; `changes` names the fields |
| `skip` | Kept | Registered with other fields, rule `skip`: the registered record stays |
| `replace` | Replace | Registered with other fields, rule `replace`: the file's fields are saved over it |
| `invalid` | Refused | The entry breaks a rule of a service record, names a dependency that is neither registered nor in the file, or shares its name with another entry. It blocks the import |

- **One `conflict` or `invalid` entry blocks the whole file.** Correct the
  file, or pick `skip` or `replace` for the conflicts.
- **A replace is a save of the record.** The builds, the creation time and
  the connections of the service stay. A field the file leaves out goes
  back to its default: a file with only `name` and `owner` clears the tags,
  the links and the dependencies of a registered service. The review names
  the fields that change.
- **An import never deletes.** A service the file does not name stays
  registered.
- The same file a second time changes nothing: every entry is `unchanged`.
- The registry reads the file again when it writes. When a change since
  the review makes an entry a conflict or refuses it, the import stops,
  writes nothing and shows the plan as it is now. Any other change gets the
  rule applied as the registry is then: under `replace` a record somebody
  edited in between is overwritten, under `skip` a name somebody
  registered in between is kept. The result names the entries that were
  handled differently than the review showed.
- A key from another answer of the API (`builds`, `connections`,
  `interfaces`, `scenarios`, `created_at`, `updated_at`) refuses its entry,
  with a sentence that says where the value belongs.
- After an import the services have no interface. **Assign connections**
  puts each connection into its service.

**Services → Export** downloads every service as that file
(`payprobe-services.json`): name and editable fields, by name. "Export,
edit, import with *Replace with the file*" changes many records at once,
and the file moves a registry to another installation. A script calls the
same routes:

```bash
# what would this file do? (a dry run: the default)
curl -sS -X POST "$PAYPROBE/api/scenarios/services/import" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  --data-binary @services.json

# write it; a registered service that differs keeps its record
curl -sS -X POST "$PAYPROBE/api/scenarios/services/import?apply=true&on_conflict=skip" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  --data-binary @services.json

# the registry as a file
curl -sS "$PAYPROBE/api/scenarios/export/services" \
  -H "Authorization: Bearer $TOKEN" -o payprobe-services.json
```

## Put connections into a service

Four ways, all the same save of the connection:

- Step 2 of the **New service** wizard, for a service that does not exist
  yet.
- **Assign connections** on the Services page: one list of all connections, a
  select per row, a filter for the ones with no service.
- The **Service** field in the connection editor (Configure, Connections).
- The **Service** field on the naming step of each connection wizard.

The banner "N connections belong to no service" counts what is left. On the
Connections page the select above the type chips filters by service;
`/connections?service=<name>` and `/connections?service=none` are links.
`/connections?service=<name>&new=1` opens the type picker for a new
connection of that service.

An outbound connection is an **interface**: PayProbe calls the service. An
inbound connection is a **stand-in**: PayProbe listens in place of the
service.

## Delete or rename a connection that scenarios use

The registry knows which scenarios reach a connection
(`GET /connections/{name}/usage`): a step picks it, a step picks a group it
is a member of, or it is the default of a step's type.

| Who deletes | What happens |
|---|---|
| The assistant, an agent | Refused while a scenario reaches the connection, and when the registry cannot answer |
| The MCP tool `delete_connection` | The same refusal. The tool has no argument that skips the question |
| A person, on the Connections page | The confirmation shows the count and up to five scenarios with how each reaches the connection. The person decides: "Delete anyway" |
| `DELETE /connections/{name}` called directly | Deleted. The route asks nothing |

After the delete the steps no longer reach the connection. A step that
picks it fails at the next run with `Unknown adapter '<name>'` until it is
repointed.

The page asks before a **rename** too. A rename writes the new name and
deletes the old one, and nothing is repointed: a step that picks the old
name and a group that lists it keep the old name. A scenario that reaches
the connection only as the default of its type is not asked about, because
the renamed record carries the default flag.

When the page cannot read the usage it says that it was not checked and the
button reads "Delete without the check" or "Rename without the check". It
never shows "No scenario uses it" for a question that was not answered.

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
adapter that an environment defines inline under the same name. Coverage
marked `via call` is delivered by a run only when the orchestrator wires
sub-scenarios (`PAYPROBE_WIRE_SUB_SCENARIOS=1`, off by default, see
"Sub-scenarios: when a `call` node counts"). The record of what a run
reached is the run stamp below.

## Requests: the collection

A **request** is one call to one connection: an action, a payload and the
checks on the answer. It is stored as a scenario with exactly one step, and
that step is an action. There is no other record. Add a second step in the
scenario editor and it is listed under the scenarios; remove the step and it
is a request again. A one-step scenario saved before this version is a
request from the first read.

On the Services page the detail lists the requests of a service under the
last results, grouped by the connection each one reaches. A row shows the
action, the name and the number of checks. A filter appears above 8
requests.

1. Press **New request** on a connection.
2. Pick the **action**. The list holds what the connection offers: its own
   named actions (`http`) or named queries (`db_probe`) first, then the
   actions of the step catalog for its type. The action is typed only when
   that list is empty (`grpc`, `mcp`).
3. Write the payload as JSON. **Insert fields** puts in the parameters of the
   action; **Insert sample** puts in a Playground sample of the protocol.
   Nothing is installed: a sample is saved only when you save it.
4. Add checks: a response field, an operator, the expected value.
5. **Save**. The request is a `component` scenario; it has versions, export
   and the project like every scenario.

| Control | What it does |
|---|---|
| Send to `<environment>` | Sends the request as it is on the screen, saved or not. See below |
| Save | Saves the name, the description and the step. Variables, pools, tags and retries of the document are kept as they are |
| Duplicate | Saves a copy and opens it |
| Delete | Deletes the scenario |
| Open in the scenario editor | The same document on the canvas, for variables, retries and more steps |

A field that differs from the saved request has a tinted left border. Leaving
with unsaved changes asks first.

### Send

`POST /playground/send-step` on the orchestrator sends one step now.

```bash
curl -X POST http://localhost:8100/playground/send-step \
  -H 'content-type: application/json' \
  -d '{"scenario": {"name": "Authorise", "steps": [{"id": "step_001", "kind": "action",
       "target": "tcp_iso8583", "action": "send_0100", "config": {"connection": "sw_auth"},
       "payload": {"pan": "4000001234567890", "amount": 10000}, "assertions": [{"field": "response_code", "operator": "eq", "expected": "00"}]}]},
       "step_id": "step_001", "environment_name": "uat"}'
```

- The step is built the way a run builds it: the environment document, the
  connection by pick, group or type default with its values for that
  environment, test data and the message format. `${...}` is resolved with
  the scenario's variables, pools and generators. The step runs in the run's
  own step runner.
- It keeps **no run record**. It writes no stamp and no row on the status
  board. Use Run for a verdict of the service.
- An environment with `mode: mock` is answered by the mock adapter. Nothing
  is dialled and the answer says `"mode": "mock"`. `GET /environments` lists
  the `mode` of every environment.
- The echoed request, the response and the assertion values pass the one
  redactor (`payprobe_common/redact.py`). A value of a secret variable shows
  as `***`.
- A real send that reached a registered connection or group is added to the
  caller's Playground history, by the connection's name. A mock answer is
  not.
- For an `http` step the echoed request carries `query`, the query
  parameters that were sent, redacted by parameter name like every other
  field. A parameter added by an `authentication` of the query kind is not
  echoed.
- Cost: one dial to the step's target and one exchange. Timeouts are the
  connection's.

| Request | Answer |
|---|---|
| a step that resolves | 200 with `{ok, status, mode, environment, target, action, connection, group, services, request, response, assertions, error, step_duration_ms, duration_ms, history_seq}`. `status` is `passed`, `failed`, `error` or `handled` |
| no `environment_name` | 400. Send never takes the default environment |
| `step_id` not in the scenario | 404 |
| a step that is not an action, or has no target or action | 400 |
| a `${...}` that only a run can know, such as an earlier step's response | 400 naming the field path and each reference, never the text around it. Nothing is sent |
| an attack option (ADR-0021) | 400, as on every ordinary entry point |

## Contracts: fill the collection from an API description

A **contract** is the OpenAPI 3 file of an `http` connection. PayProbe reads
its operations, offers each one as a request and shows which of them a
request or a scenario step already calls.

1. Open the service. On an `http` connection press **Contract** (Requests
   section) or **Add a contract** (Connections section).
2. **Upload a contract**: a `.json`, `.yaml` or `.yml` file, 2 MiB at most.
   The file is read from your disk. Nothing is fetched from a URL.
3. The panel lists the operations by tag. Each has a state:

   | State | Meaning |
   |---|---|
   | Request | A request (a one-step scenario) on this connection calls it. The chip opens it |
   | In a scenario | Only a step of a longer scenario calls it |
   | Not called | Nothing calls it |
   | Not offered | No request can be made from it; the line says why |

4. **Add** on a row, or **Add all N**, creates the requests. With a filter
   set the button adds the operations shown.
5. Open a request, pick an environment and **Send**.

What **Add** does, for each operation, and nothing else:

- It makes sure the connection holds a named action with that method and
  path. An action you wrote by hand with the same method and path is used as
  it is, whatever its name. Otherwise the action is written on the
  connection under the operation's name.
- It makes sure a request of that action exists. Otherwise it saves a
  `component` scenario of one step with the sample payload and one check,
  `status_code eq <the lowest 2xx the contract documents>`.
- A second Add changes nothing. One call creates 200 requests at most; the
  page sends the rest in further calls.

**The connection stays the home of what is sent.** A run and Send read the
connection's `actions`, never the contract. Deleting or replacing a contract
breaks no request and no scenario; only the list of operations and the
counts change.

How an operation becomes an action:

| In the contract | On the connection |
|---|---|
| `operationId` matching `^[A-Za-z0-9_.-]{1,80}$` | The action's name. Otherwise `<method>_<path words>`, and `_2` for a second use |
| `/orders/{orderId}` | `path: /orders/${request.orderId}`. The value comes from the payload |
| query parameters | `query: [names]`. A payload key of that name is sent as a query parameter when the payload holds it |
| a path or query parameter the body does not also name | `body_omit: [names]`: kept out of the body of a write |
| `application/json` body, an object | The payload |
| `application/x-www-form-urlencoded` body | `content_type: form` |
| any other body, or a JSON body that is not an object | Listed with the reason. The request is created with the parameters only |
| header and cookie parameters | Listed, not sent. Headers belong to the connection |
| a path parameter named outside `[A-Za-z0-9_-]` | Not offered |
| `servers` | Not applied. The connection's `base_url` is the address. The panel shows the contract's server path (`/v1`) beside it and warns when the base URL does not end with it |

The sample payload holds the path parameters, the required query parameters
and the body's sample, from `example`, `default`, `const` and `enum` where
the contract gives them. An optional query parameter is not in the sample:
add its key to the payload and it is sent. A value under a secret-named key
(`password`, `client_secret`, `api_key` and the like) is left empty.

```bash
# upload (the body is the file itself, JSON or YAML)
curl -X PUT 'http://localhost:8000/connections/orders_api/contract?file_name=orders.yaml' \
  --data-binary @orders.yaml
# add two operations, or every offered one with {"all": true}
curl -X POST http://localhost:8000/connections/orders_api/contract/requests \
  -H 'content-type: application/json' \
  -d '{"operations": ["GET /orders/{orderId}", "POST /orders"]}'
```

What is read and what is refused:

| Document | Answer |
|---|---|
| OpenAPI 3.0 or 3.1, JSON or YAML | 200 with the contract, its operations and `changes` against the upload it replaced |
| Swagger 2, or no `openapi` field | 400 that says so. Convert it first |
| larger than 2 MiB | 413. The bound is counted while the body is read |
| more than 2,000 operations | 400 |
| not valid JSON or YAML, or no `paths` | 400 with the reason |
| a `$ref` to another file or a URL | Read as an empty value. Nothing is fetched. Local `#/...` references are followed, 8 levels deep at most |
| a connection that is not `http` | 400 naming its type |

Where the counts show: `x/y operations` on a service row of the list, a
contract line on the interface, a chip on the connection in the Requests
section. A service whose contract has operations nothing calls gets the
gap chip "N operations not called".

In the scenario editor, the **Action** list of a step that picks an `http`
connection shows that connection's own actions first, with the contract's
summary under the list.

## Builds: which version was tested

A **build** is the version of a service deployed in one environment: a tag,
a number or a commit, with an optional source (a pipeline run, a release
link). It is declared. PayProbe does not ask the running system and does
not verify the value.

```bash
curl -X PUT http://localhost:8000/services/fraud-api/builds/uat \
  -H 'content-type: application/json' \
  -d '{"version": "4.2.0", "source": "pipeline 811"}'
```

| Request | Answer |
|---|---|
| a registered service and environment | 200 with `{version, source, set_by, set_at}` |
| the same `version` and `source` again | 200, nothing is written; `set_by` and `set_at` keep saying who declared this build first |
| an environment that is not registered | 400. A build is declared for a registered environment |
| a service that is not registered | 404 |
| `version` empty or longer than 200 characters, `source` longer than 200, a control character, an unknown key | 422 |
| a `source` that is a URL with a user or password | 422. A service record holds no credential |
| a 51st environment on one service | 400. A service holds builds for 50 environments at most |

`DELETE /services/{name}/builds/{environment}` clears one. It accepts any
stored key, so the build of an environment that was renamed or deleted can
be cleared. 404 when there is none.

- `set_by` is the caller of the verified token (`sub`, else `email`).
- `PUT /services/{name}` does not take `builds` (422) and does not drop
  them: saving the form keeps the builds.
- A build write does not rebuild the coverage index.
- A deploy pipeline is the intended caller. The Builds panel shows the call
  for the open service under **From a pipeline**. Give the pipeline a token
  of its own.

What a declared build does:

1. A run that names the environment is stamped at its start with the build
   declared then (next section). A build declared while the run is going
   does not change it.
2. A sign-off of that run lists the services it covered with the build of
   each, who declared it and when (`provenance.services`). When the run
   covered exactly one service and it had a build, that build is the
   sign-off's `system_under_test`. A run that covered two services names no
   single system under test. Both values are inside the content hash.
   Sign-offs frozen before phase 5 are not changed and have no `services`
   key.
3. The status board says which build each verdict judged. The Services page
   compares it with the build declared now.

The **Builds** panel of a service has one row per environment that holds a
declared build or a result:

| State | Meaning |
|---|---|
| Tested | the last run that reached the service there judged the declared build |
| Not tested yet | a build is declared, and the last run judged another build or none |
| No run yet | a build is declared and no run reached the service there |
| No build declared | a result exists and nothing is declared |
| Unknown | the orchestrator is older than phase 5 and does not say what its run judged |

A "not tested yet" environment also turns its result chip dashed, on the
list and on the detail, with the declared build beside the verdict.

## What a run reached: the stamp

When the orchestrator builds a run it wires every step to a connection. It
then writes `services` on the run record: for each registered service the run
reaches, the ids of the scenarios that reach it.

```json
{"fraud-api": {"scenario_ids": ["scn-84a1ba53", "scn-3eea785c"],
               "build": "4.2.0", "source": "pipeline 811",
               "set_by": "ci-fraud", "set_at": "2026-12-28T07:42:40+00:00"}}
```

- It is read from the wired run, with the flags this orchestrator runs with
  and the environment's own adapters. The index is not consulted.
- `scenario_ids` are the ids of the run summary. A data-driven run lists one
  id per row (`<id>#r1`, `<id>#r2`).
- `build`, `source`, `set_by` and `set_at` are the build declared for the
  run's environment when the run started. All four are `null` when none was
  declared, when the run carries an inline environment, and when the
  registry did not answer at that moment (one WARNING in the orchestrator
  log; the run starts). Nothing reads the registry for a build afterwards.
- A stamp written before phase 5 holds `scenario_ids`, `build` and `source`
  only, the last two `null`. Readers take a missing key as `null`.
- Fixture scenarios are not counted.
- The stamp is `{}` when the run reaches no registered service, when the
  registry could not be read at run build, and on runs stored before the
  stamp existed.
- A security run and a load run are not stamped.
- `GET /runs/{id}` returns it. The run report shows it as links to the
  Services page. It is not part of the run summary. A sign-off frozen from
  phase 5 on reads the services and their builds from it into its
  provenance.

## Sub-scenarios: when a `call` node counts

A `call` node runs another scenario as a sub-scenario. Whether the steps of
that sub-scenario are wired like a scenario's own steps is one orchestrator
setting, `PAYPROBE_WIRE_SUB_SCENARIOS`. It is **off by default**, because
turning it on changes where the steps of existing sub-scenarios dial.

| A step inside a sub-scenario | Off (default) | On |
|---|---|---|
| picks a connection or a group | dials the environment's adapter named by its `target`; the pick is not used | dials the connection or the group |
| picks nothing | dials the environment's adapter named by its `target` | dials the default connection of its type, if there is one |
| is pinned to another environment | the pin is not used | takes that environment's values |
| names a message format | packs with the adapter's own table | packs with the format; the format's encoding binds the adapter |
| in the stamp, on the board, in a sign-off | not counted, unless a scenario's own step placed the same connection | counted like any step |
| under a load run | not judged by the refusals for provider connections and database probes | judged like any step |

- **Before turning it on, read the orchestrator log.** While the setting is
  off, a run that holds such a step writes one WARNING, once per distinct
  finding in that process:
  `2 step(s) of call sub-scenarios keep their catalog target: step 's1' of
  'issuer flow' dials 'tcp_iso8583', not 'issuer_conn'; ...`. It names each
  step, the adapter it dials today and the connection it would dial. Ten
  steps are named, the rest are counted.
- **Look for `(no connection of that name is registered)` in that line.**
  Nothing used the picks inside sub-scenarios before, so one can name a
  connection that was deleted since. Off, that step passes on the
  environment's adapter. On, it is pointed at a name no adapter carries and
  fails with `Unknown adapter '<name>'`, as it would in a scenario. A pick
  that names a participant group carries the same mark and is fine: open
  the step and check which of the two it is.
- **Turn it on:** set `PAYPROBE_WIRE_SUB_SCENARIOS=1` in the environment of
  the orchestrator (the compose files pass the variable, default `0`) and
  start the orchestrator again. `1`, `true` and `yes` turn it on.
- **Turn it off:** unset it or set `0`, and start the orchestrator again.
  Nothing is stored: the setting is read once, when the orchestrator
  starts, and applied when a run is built.
- **See how it is set:** Settings, System shows "Sub-scenario steps wired"
  (`runtime.sub_scenarios_wired` of `GET /system` on the orchestrator). An
  orchestrator from before 2026-12-30 reports nothing and the panel says
  "not reported".
- **What can change when it is on:** a sub-scenario step dials another
  host; a step whose pick names nothing fails; a message format that cannot
  be read stops the run with a 404, and two formats with different
  encodings on one adapter with a 400; a run stamps more services, so a new
  sign-off lists them and names no `system_under_test` when it now covers
  more than one. Stored sign-offs do not change.
- **A host that is down** is found by the phase 1 health check, which
  reads sub-scenario steps. The scenario that calls the sub-scenario is not
  marked BLOCKED for it: blocking reads a scenario's own steps only. It
  runs, its `call` step fails, and the run is failed. That rule is older
  than the setting; the setting changes which host is checked.
- A security run reads its endpoints from the wired steps. With the setting
  on, a connection picked inside a sub-scenario must be a target of the
  authorisation record, or the start is refused.
- Fixture scenarios are wired the same way. A step inside a loop container
  of a sub-scenario is a step like any other.

## Run a service

`POST /runs` with `service` and `environment_name` runs every scenario that
covers the service, requests and scenarios of several steps together. The
orchestrator reads the list from the registry when the run starts. There is
no "requests only" run: it would replace a failed verdict of the service with
the result of a smaller run.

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
| `service` with `with_dependents: true` | The run also takes every scenario of the services that depend on it (next section). Label `service: <name> with dependents` |
| `with_dependents` without `service` | 400 |
| `with_dependents` against a scenario-service without the impact route | 502. The run is not started; it never falls back to the service alone |

The answer of `POST /runs` echoes `with_dependents`. An orchestrator from
before phase 5 ignores the key, starts the service alone and echoes nothing.

A run by service never falls back to another selection. The same request
works in a schedule (`POST /schedules` refuses the two-selector form when it
is saved; the service is resolved at each firing), in the MCP tool
`run_scenario` (`service=`) and in a workflow `run` node (`service` in the
request, refused beside another selector when the workflow is published; the
node needs its approved gate like every run node). All three carry
`with_dependents` too, and refuse it without `service`.

On the Services page the **Run all** control of a service takes an
environment and starts that run after a confirmation. It is off, with the
reason in its tooltip, when no request or scenario covers the service or the
orchestrator lists no environment. Every signed-in user can start it.

## Impact: when a service changes

`GET /services/{name}/impact` answers what a change of one service reaches:
the services that depend on it, directly or through another, and every
request and scenario that covers any of them.

```json
{"service": "hsm", "depth": 5, "truncated": false,
 "services": [
   {"name": "hsm", "title": "HSM farm", "lifecycle": "active", "tier": "critical", "depth": 0, "through": "", "scenarios": 1},
   {"name": "card-switch", "title": "Card switch", "lifecycle": "active", "tier": "critical", "depth": 1, "through": "hsm", "scenarios": 1},
   {"name": "acquirer", "title": "Acquirer gateway", "lifecycle": "active", "tier": "standard", "depth": 2, "through": "card-switch", "scenarios": 0}],
 "scenarios": [
   {"id": "scn-ff6c4737", "name": "HSM health", "test_class": "component", "project_id": null, "services": ["hsm"], "via": "direct", "request": true}]}
```

- The walk follows "used by" breadth first, 5 levels at most. `?depth=`
  lowers it; `depth=0` is the service alone; a negative value is a 400.
  `truncated` is `true` when a dependent exists beyond the depth.
- Each service is listed once, at its shortest distance, with `through`:
  the service it was reached from. A cycle in `depends_on` is harmless.
- A scenario is listed once, with the services of the set it covers.
- 404 for a name that is not registered.

On the Services page a service that others depend on shows the block **If
this service changes** under Dependencies: the dependents by level, how
many requests and scenarios cover each, a warning that names every
dependent nothing covers, and **Run with dependents**. That control sends
`{"service": "<name>", "environment_name": "<env>", "with_dependents": true}`.
**Run all** on the header stays the service alone.

"Depends on" is what people typed on the service records. A dependency
nobody recorded is not in the answer.

## The status board

`GET /services/status` on the orchestrator answers one row per service and
environment: the verdict of the run that finished last there and reached the
service. Filters: `service`, `environment`.

```json
[{"service": "fraud-api", "environment": "uat", "run_id": "037a329e-...", "verdict": "failed", "finished_at": "2026-12-27T18:18:02+00:00", "build": "4.2.0"}]
```

`build` is the build that run judged, read from the run's stamp. It is
`null` when the run declared none, when the run is older than phase 5 and
when the run record was deleted. A declared build then reads "not tested
yet" on the page, never "tested".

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
| `GET /services` | `{services, total, unassigned_connections, owners, tags}`. Each service carries the counts `interfaces`, `stand_ins`, `scenarios`, `requests`, `used_by`. `scenarios` counts every covering scenario, requests included. Filters: `owner`, `tier`, `lifecycle`, `tag`, `q` |
| `POST /services` | 201 with the record. 409 when the name is taken, 422 for a field out of bounds, 400 for an unknown `depends_on` name |
| `GET /services/{name}` | The record plus `interfaces`, `scenarios`, `depends_on_services`, `used_by`. A scenario row carries `request`; when it is `true` also `target`, `action` and `checks`. 404 when unknown |
| `PUT /services/{name}` | The saved record. The body has no `name` and no `builds` (422); the stored builds are kept. 404, 422, 400 as above |
| `DELETE /services/{name}` | 204. 409 while a connection names it or a service depends on it; `detail` is `{message, connections, services}`. Nothing is cascaded |
| `POST /services/import` | The body is the services file. A dry run unless `?apply=true`; `?on_conflict=` is `fail` (default), `skip` or `replace`. 200 with `{applied, dry_run, on_conflict, total, counts, blocked, entries}`; an entry is `{index, name, action, changes, problems}`, a problem `{field, message}`. With `apply`, a blocked file is a 409 (conflicts only) or a 422, the same object in `detail`, nothing written. 422 for a body that is not a services file, 413 above `MAX_BODY_BYTES` |
| `GET /export/services` | The services file of the whole registry, as a download. No build, no membership, no timestamp |
| `GET /services/{name}/impact` | `{service, depth, truncated, services, scenarios}`: the dependents and what covers them. `?depth=` 0 to 5. 404 when unknown, 400 for a negative depth |
| `PUT /services/{name}/builds/{environment}` | Body `{version, source}`. 200 with `{version, source, set_by, set_at}`. 404, 400, 422 as in the Builds table |
| `DELETE /services/{name}/builds/{environment}` | 204. 404 when the service or the build is not there |
| `GET /connections?service=<name>` | The connections of one service; `none` gives the ones with no service |
| `PUT /connections/{name}` with `service` | 400 when the name is not registered, 422 when it is not a valid name |
| `GET /connections/{name}/usage` | `{connection, scenarios, total}`: the scenarios with a step that reaches the connection. Each is `{id, name, how}`; `how` lists `pick`, `group`, `default`. 404 when unknown, never an empty list. The assistant tool, the MCP tool `delete_connection` and the Connections page read it before a delete |
| `GET /connections/{name}/actions` | `{connection, type, mode, service, actions}`: what a request on this connection can pick. Each action is `{target, name, label, source, group, payload_hint, params, response_fields}`; `source` is `connection` for the connection's own named actions and queries, `catalog` for the step catalog. An own action that the contract describes also carries `operation`, `summary` and `sample`. Names and shapes only, no configuration value. An empty list for a type with no catalog target. 404 when unknown |
| `PUT /connections/{name}/contract` | The body is the OpenAPI 3 document, JSON or YAML; `?file_name=` is kept for display. 200 with the contract view plus `changes` (`added`, `removed`, `changed`, 100 ids each at most, and the whole counts). 404, 400, 413 as in the table above |
| `GET /connections/{name}/contract` | `{connection, kind, title, version, openapi, file_name, sha256, size, uploaded_at, uploaded_by, server_paths, operation_count, covered, with_request, operations, unmatched_actions}`. An operation is `{id, name, method, path, summary, tag, deprecated, params, body, payload, responses, issue, offered, state, action, requests, scenarios}`; `state` is `request`, `scenario` or `none`. `lost_actions` lists the action names that steps use and the connection does not hold: `{name, sends, steps, requests, operation}`. 404 when the connection has no contract |
| `DELETE /connections/{name}/contract` | 204. Requests and actions stay. 404 when there is none |
| `POST /connections/{name}/contract/requests` | Body `{operations: [ids]}` (200 at most) or `{all: true}`, optional `project_id`. 200 with `{actions_added, requests_created, existing, skipped, failed, remaining}`. 404 for an unknown connection, contract or project; nothing is written then |
| `GET /contracts` | `{contracts}`: every contract without its operations, with the counts. `orphan` is `true` when no connection of that name is registered |

`GET /services` adds `operations` and `operations_covered` to each service,
and an interface in `GET /services/{name}` carries `contract`
(`{title, version, operations, covered, with_request}`) or `null`.

The record in `GET /services` and `GET /services/{name}` carries `builds`:
`{environment: {version, source, set_by, set_at}}`, `{}` when none.

On the orchestrator (port 8100): `POST /runs` with `service` and
`with_dependents`, `GET /services/status` with `build`, `services` in
`GET /runs/{id}`, `provenance.services` in a sign-off and
`POST /playground/send-step`, all described above.

## Tools for models

| Tool | Where | Answer |
|---|---|---|
| `list_services` | assistant, agents, MCP | The list of `GET /services`, with the same filters |
| `get_service` | assistant, agents, MCP | The detail of `GET /services/{name}` plus `status`, the board rows of the service. When the orchestrator cannot be read, `status_note` says so instead |
| `run_scenario` with `service` | MCP | Starts the run by service; `with_dependents=True` widens it to the dependents |

Both service tools are read tools. No tool creates, changes or deletes a
service. A workflow starts a run by service only through a `run` node.
`get_service` shows which covering scenarios are requests, the contract
counts of each interface, the declared `builds` and the `build` each board
row judged. No tool declares or clears a build: a declared build enters a
signed hash (`mcp-server/tests/test_no_contract_tool.py`). No tool uploads or deletes a contract or adds its
operations (`mcp-server/tests/test_no_contract_tool.py`). No tool sends a
request: `mcp-server/tests/test_no_send_step_tool.py` holds that for the
assistant, the agents and MCP. A model that may write scenarios can save a
one-step scenario through the journalled scenario tool, and it is then a
request.

The assistant tool `delete_connection` asks `GET /connections/{name}/usage`
first. It refuses while a scenario reaches the connection: by a step that
picks it, through a group it is a member of, or as the default of a step's
type. It also refuses when the registry cannot answer. A bare step whose
`target` merely spells the connection's name is not a use.

The MCP tool `delete_connection` asks the same route and refuses in the
same cases. Only one answer lets it delete: the usage of that very
connection with an empty list. A 404, an error or any other answer is a
failed tool call that says "nothing was deleted". The name is quoted as one
path segment, so `sw?x` asks about `sw?x` and not about `sw`. A delete
answers `{deleted: name}`.

An interface in `GET /services/{name}` shows the address (`host:port`, a URL
without user information, or a broker), the channel (subject or topic) and the
same per environment from the override matrix. It never shows a secret; the
routes are in the masked-read sweep of
`scenario-service/tests/test_secrets_masked.py`.

Every route needs the same credential as the other registry routes. No route
checks a role: every signed-in user can edit every service, and import and
export all of them.

`POST /services/import` cannot be mistaken for a service named `import`:
no `POST /services/{name}` exists, and that service keeps its GET, PUT and
DELETE. The export lives outside `/services/` for the same reason: `export`
is a legal service name.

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
- The Services page protects its own Run all control: an orchestrator that
  answers 404 on `GET /services/status` is older than phase 2, and Run stays
  off with that reason.
- Update scenario-service with or before the orchestrator. A run by service
  against a scenario-service without `GET /services/{name}` answers 502.

Phase 3 stores nothing new and migrates nothing. A request is a scenario
document as before. An orchestrator from before phase 3 answers 404 on
`POST /playground/send-step`; the page then says that Send is not there and
points to Run. A scenario-service from before phase 3 answers 404 on
`GET /connections/{name}/actions`; the editor then lets you type the action.

Phase 4 adds the file `contracts.json` beside `services.json`
(`/data/contracts.json` in the compose files; the setting `CONTRACTS`
overrides the path). It starts with `"format": 1` and follows the rules of
`services.json`: a newer format or invalid JSON stops the start, and the
file is never overwritten. Nothing is added to the connection record. With
a PostgreSQL `DATABASE_URL` and no `CONTRACTS` path the contracts are in
memory and lost on restart; the actions and the requests made from them
stay. Every compose file gives a file path by default.

- **Update the workers and the orchestrator before the registry and the
  portal.** A request added from a contract uses the action keys `query`
  and `body_omit`. A worker from before phase 4 ignores both: it sends no
  query parameter and leaves the path and query names in the body. Requests
  with neither a query parameter nor a path parameter on a write are sent
  the same by both.
- A downgrade of the registry keeps working: the older version ignores
  `contracts.json`, and the actions and requests already added stay, being
  ordinary connection and scenario data.
- The four nginx files (`infra/nginx/nginx.conf`, `nginx.dev.conf`,
  `nginx.minimal.conf` and `deploy/nginx/nginx.conf`) set
  `client_max_body_size 3m` on `/api/scenarios/`, so a contract of up to
  2 MiB passes and the registry gives the 413 itself.
  **Reload nginx after the update**, or an upload above 1 MB answers 413
  from nginx. The registry's own request limit, `MAX_BODY_BYTES` (1 MiB),
  still holds for every other route.
- A registry from before phase 4 sends no `contract` field. The page then
  shows no contract control.
- A contract outlives its connection. Deleting a connection keeps its
  contract; `GET /contracts` marks it `orphan` and
  `DELETE /connections/{name}/contract` removes it. A connection registered
  again under the same name shows it again.

Phase 5 stores `builds` inside the service document of `services.json`,
which stays format 1, and adds no column and no table to the run database.
The judged build of a board row is read from the stamp of its run.

- **Update the registry and the orchestrator before the portal.** The page
  works against older ones: without `builds` the panel says the registry
  is older; without the impact route the block says so; without `build` on
  a board row the state is "Unknown"; without the echo of
  `with_dependents` the page says the run is narrower than asked.
- An orchestrator from before phase 5 ignores `with_dependents` and runs
  the service alone. Update the orchestrator before the MCP server and
  agent-hub, and before a schedule or a workflow `run` node carries the
  flag.
- A new orchestrator against a registry without the impact route answers
  502 for a run with dependents and starts nothing.
- **A downgrade of the registry loses builds.** The older version rewrites
  a service document from the fields of its form, so the next save of a
  service drops its `builds`. Runs and sign-offs already stamped keep
  theirs.
- A sign-off frozen after the upgrade has `provenance.services` inside its
  hash. Sign-offs frozen before are not rewritten and keep their hash.

Phase 6 stores nothing new: an import writes the documents `POST /services`
writes, and `services.json` stays format 1.

- A registry from before phase 6 answers 405 to `POST /services/import`
  and 404 to `GET /export/services`. The page says the registry is older.
  Update the registry before the portal.
- A file exported by one release is read by the same or a newer one. An
  older release refuses an entry with a field it does not know.
- A downgrade needs nothing: imported services are ordinary records.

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

The request mark is computed in the same pass as the index, from the steps
it already reads. `GET /connections/{name}/actions` reads one connection and
the in-memory step catalog. A Send costs what one step of a run costs, plus
the run build for one scenario (the registry reads of the environment, the
connections and the variables). It is a person's click, not a load path. Not
measured.

The contract counts are computed on each read of the list and the detail,
from the stored operations and the steps the index already holds. Measured
2026-12-28 on an Apple M2, Python 3.13.2, in-memory stores, in-process
client, with 20 contracts of 500 operations each and 2,000 requests:
`GET /services` 13.8 ms (median of 15 reads), `GET /services/{name}` 4.9 ms,
`GET /connections/{name}/contract` 5.1 ms, `GET /contracts` 13.7 ms. Reading
an upload runs off the event loop: 48 ms for a 1.7 MB JSON document of 2,000
operations, 186 ms for a 0.6 MB YAML one. Adding 100 requests took 24 ms.
`contracts.json` is rewritten whole on every upload and delete; a stored
contract of 2,000 operations is about 1 MB. Not measured: PostgreSQL as the
scenario store.

Phase 5, measured 2026-12-28 on the same machine, in-memory stores,
in-process client, with 200 services in a dependency tree, 400 connections
and 1,000 one-step scenarios: `GET /services/{name}/impact` 3.2 ms (median
of 30 reads) for 63 services and 315 scenarios, `GET /services` with a
build on every service 6 ms. The orchestrator reads `GET /services` once
when it starts a run that covers a service and names a registry
environment, and the impact route once for a run with dependents. Neither
is on a message path. A build write rewrites `services.json` once and does
not rebuild the index. Not measured: PostgreSQL as the scenario store.

Phase 6, measured 2026-12-29 on the same machine, in process, file-backed
store, with a file of 500 services (97 KB, each with a link, two tags and
one dependency): dry run 6 ms, apply 8 ms with the one save of
`services.json` (246 KB), dry run against the registry that holds all 500
10 ms, export 3 ms. The coverage index is rebuilt once, on the next read.

## Limits of this version

- **An import carries service records only.** No connection is assigned,
  no build is declared and no request is created by a file (ADR-0022
  item 43 for membership). After an import the connections are assigned in
  the panel, one by one.
- No role is checked on an import: every signed-in user and every token
  can write 500 records in one call. `on_conflict=replace` overwrites the
  fields of every registered service the file names; the earlier values
  are not kept anywhere. Export first.
- An import is all or nothing. The entries that pass are not written
  without the ones that fail.
- A file is JSON. CSV and YAML are not read, and nothing is fetched from a
  URL.
- An entry that breaks the record's rules is not checked for its
  dependencies in the same dry run; the next one, after the correction,
  reports them.
- The write carries no precondition on the reviewed plan. Two people who
  import or edit at the same time get the rule of the later write.
- **An export can be larger than an import takes.** The export has no
  bound; an import takes 500 entries and 1 MiB (about 250 entries when
  every description is 4,000 characters). Cut a larger file by hand and
  import the parts dependencies first. A dependency cycle across two parts
  is refused in both: import one side without the edge, then the full
  entries with `on_conflict=replace`.

- **A run wires the steps of a `call` sub-scenario only with
  `PAYPROBE_WIRE_SUB_SCENARIOS=1`, and the default is off.** Off, a step
  inside a called sub-scenario that picks a connection dispatches to the
  environment's adapter named by its `target`, not to the connection. The
  list marks such coverage `via call`: it is then a forecast only. A run by
  service includes those scenarios, and can file no result for the service.
  The stamp counts a sub-scenario step only when the run placed its target.
  Turning the default on is ADR-0022 item 45.
- **With that setting off, the load refusals do not read sub-scenario
  steps.** A database probe or a provider adapter that the environment
  defines under the `target` of a sub-scenario step is dialled at the
  target TPS and not refused (ADR-0022 item 44). With the setting on they
  are read.
- The Services page does not read how the orchestrator is set. Its text
  about `via call` describes both cases and points at Settings, System.
- **`DELETE /connections/{name}` asks no usage**, by decision (ADR-0022
  Decision 63): the assistant's journal revert deletes through it. The
  assistant tool, the MCP tool and the Connections page ask before they call
  it. A script that calls the route with a token is not asked.
- The question and the delete are two calls. A scenario saved between them
  is not seen.
- The usage lists scenarios only. A participant group that lists the
  connection, a participant flow whose trigger names it and a connection
  that inherits from it (`extends`) are not in the answer (ADR-0022
  item 47).
- A rename through the API (`PUT` the new name, `DELETE` the old one)
  repoints nothing and is not asked about. Only the Connections page asks.
- Most MCP tools put an id or a name into the URL unquoted, so `?` or `#`
  in an argument cuts the path (ADR-0022 item 46). `delete_connection`
  quotes its name.
- A board row is keyed by names. A service deleted and registered again
  under the same name shows the rows of its predecessor. A row for a deleted
  or renamed environment stays; nothing removes it.
- A run with an inline environment, a run on the default environment, a load
  run and a security run file no result.
- **A build is declared, not measured.** Nothing compares it with the
  running system. A wrong declaration puts a wrong version in the stamp
  and in a signed sign-off. Every signed-in user and every token can
  declare one; no role is checked.
- One build per service and environment. Two deployments of one service in
  one environment (blue and green) cannot be told apart.
- A build is keyed by the environment's name. A renamed environment leaves
  the old key, marked "not registered" on the page, until it is cleared.
- A run with an inline environment, a load run and a security run carry no
  build.
- Impact follows `depends_on` only, 5 levels at most. It does not read the
  network canvas or traffic.
- A run with dependents includes scenarios that reach a dependent only
  through a `call` node; such a run can file no result for that dependent
  unless sub-scenarios are wired (`PAYPROBE_WIRE_SUB_SCENARIOS=1`).
- The New service wizard has no transaction. A failed write leaves a
  service that exists with less than was asked; the last step lists it and
  retries. Leaving that screen loses the list: the service page then shows
  what is there.
- The wizard creates. It does not edit a service and does not create a
  connection; it links to the connection wizards.
- **A contract is an OpenAPI 3 file on an `http` connection.** gRPC,
  ISO 8583 and Avro contracts are not built (ADR-0022 item 21).
- A contract is not a validator. An answer is not checked against the
  contract's response schema; the generated request checks the status code
  only. No mock or simulator is generated from a contract.
- Header and cookie parameters, multipart bodies and JSON bodies that are
  not an object are listed and not generated.
- Coverage of an operation reads the connection's base `actions`. An
  environment override that carries its own `actions` is not compared. A
  step inside a `call` sub-scenario and an `http` node with a typed URL are
  not counted.
- **A connection editor that was open before an Add and is saved after it
  writes its older `actions` back.** A request then names an action the
  connection does not hold, and the `http` adapter sends such a step to the
  base URL: `POST /` with the payload, `GET /` without one. That is a wrong
  call to a real system. The contract panel shows it in a red block ("N
  steps name an action this connection does not hold") with the requests
  and **Write the actions again**; `lost_actions` in
  `GET /connections/{name}/contract` carries the same. The repair writes
  the actions and creates no second request. Without a contract nothing
  warns.
- The contract panel is on the Services page, so a connection that belongs
  to no service has no contract control. An orphan contract is listed and
  deleted through the API only.
- In the scenario editor a step that picks no connection (the type default)
  sees the catalog's actions only.
- Every signed-in user can upload, replace and delete a contract. A contract
  is test content: do not upload a file with real credentials in its
  examples. Values under secret-named keys are dropped; other example
  values are kept and shown.
- **A request sends one step.** A reference to an earlier step's answer
  cannot be sent alone: Send answers 400 and names it. Chain the calls in a
  scenario.
- The request editor does not edit scenario variables, pools, tags, retries
  or the step timeout. It keeps them on save. Open the scenario editor for
  them.
- For a `grpc` or `mcp` connection the action is typed: the step catalog has
  no target for these types.
- Every signed-in user can save, send and delete a request. No role is
  checked, as on the other registry routes.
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
