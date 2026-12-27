# ADR-0021: A security test module: attack your own test targets, with a record that allows it

**Status:** Accepted (2026-12-26). The owner took every recommendation: Q1 option 1, Q2 option 1, Q3 option 1, S1 (c), S2 (b), S3 (b), S4 (b), S5 (b), S6 (b), S7 (b), S8 (a), and the proposed numbers (50 requests per second, 20,000 requests, 1,800 seconds, a record valid 30 days, a risk acceptance valid 90 days, sign-off approval by a human `admin` or `operator`). Phase 0 (the five platform fixes) was built the same day and merged as PR #28. Phase 1 (safety) was built the same day behind `PAYPROBE_SECURITY_MODULE` (default off) and merged on 2026-12-27 as PR #29. Three points of it differ from the decision as written (the class is set on the orchestrator and derived from the audit chain, action item 5; load workers and flow hosts refuse a scope, action item 7; the roles for revoke and stop-one, under item 4): the owner confirmed all three as built on 2026-12-27. The owner's click-through with two real users is still owed. Phase 2 (the first four checks, findings and the gate) is built on `feat/adr-0021-phase-2` (2026-12-27): the backend and its tests are done and green, the portal Runs and Findings tabs are built and the host `npm run build` (production, AOT) is verified clean; only the click-through with a running stack and two real users is owed, as on every ADR. Revised on 2026-12-26 before acceptance, after the owner's clarification: the module is an optional part of the testing platform with its own Security menu group (Decision 22).
**Date:** 2026-12-26
**Deciders:** David (platform owner)

## Context

The goal: a payment organisation attacks its own test applications and
environments from one place, sees what failed, fixes it and proves the fix.
A security run produces findings with evidence, a retest, and a gate in the
Go/No-Go report. The build brief is
`web/docs/platform-security-module-brief.md` (2026-12-26, in the website
repository). Its code references were written at commit `3cd142b`. Every one
used below was read again on 2026-12-26 at `main` `0ff68d4`.

### What exists and its limit (confirmed 2026-12-26)

| Building block | Where | Limit |
|---|---|---|
| Seeded frame corruption `garbage`, `bad_mti`, `bad_length`, `flip_bits` | `worker/adapters/tcp/chaos.py:41` | Simulator replies and the proxy only. Not field-aware |
| Change a field in a relayed frame | `_mutate`, `worker/adapters/tcp/proxy.py:312` | Re-packs with `iso8583.pack`, no MAC. A scenario step cannot do it |
| MAC build and verify | `payprobe_common/iso8583/mac.py` (`pack_with_mac`, `verify_mac`, `unpack_and_verify`) | None for this module |
| ARQC, PIN block, CVV, DUKPT | `worker/engine/crypto_tools.py` | The VISA simulator derives the session key from the ATC (`scheme/visa.py:288`) and keeps no ATC history: a repeated cryptogram verifies again |
| HTTP step that expects a refusal | `accept_statuses`, `worker/adapters/http/adapter.py:102` | It only adds accepted codes. A 200 still passes. `followRedirects` defaults to true (`engine/http_runner.py:255`) |
| Signed webhooks with a fault | `worker/adapters/http/webhooks.py:113` | The `malformed` fault appends `,"<<malformed>>` after signing: invalid JSON, so it tests the parser, not the signature check |
| Capture to scenario | `worker/adapters/tcp/replay.py` (ADR-0018) | It refreshes STAN and RRN. A regression replay, not a replay attack |
| Luhn-valid test PANs | `worker/engine/generators.py:422` | No list of allowed ranges, no detector for the moment a target starts to block |
| Score, gates, snapshot | `orchestrator/api/resilience.py`, `report_service/gates.py`, `orchestrator/api/signoff_store.py` | `RESILIENCE_RUNS` is a dict in memory (`orchestrator/api/main.py:3207`). Nothing verifies `content_hash` after creation |
| Refusal of `external: true` targets | `_refuse_external_load_targets`, `orchestrator/api/main.py:1957` | Load runs only, connection label only. A provider URL typed into an `http` node is not checked |

Missing today: a fuzzer, a duplicate check, an idempotency check, a card-data
leak scanner, a TLS check, a findings model, a record that a target may be
tested, and an enforced difference between production and test.

### Facts the design has to respect

1. **No service except agent-hub checks roles.** `require_roles` lives in
   `agent-hub/agent_hub/auth.py:146`. The orchestrator and scenario-service
   authenticate and stop there (assessment item 9). `require_roles` returns
   dev claims at line 157, before it looks at `human`.
2. **An environment has no class.** `EnvironmentDraft`
   (`scenario-service/api/environment_store.py:40`) is `name`, `description`,
   `adapters` and free extra keys. `mode: mock` selects mock adapters and is
   the only signal. It is a label. ADR-0010 learned on 2026-12-25 that a
   label is not proof of where a call lands.
3. **Sockets open in many places.** 21 call sites in 10 worker files open a
   connection (`tcp/adapter.py`, `tcp/proxy.py`, `hsm/adapter.py`,
   `engine/http_runner.py`, `http/webhooks.py`, `grpc`, `nats`, `kafka`,
   `messaging/avro.py`), plus `db_probe` and `mcp_client` (a stdio transport
   starts a local process). The orchestrator runs the same worker code
   in-process for functional runs, the playground, `/connections/test`,
   `/hsm/command`, `/nodes/execute` and in-process networks. A rule enforced
   only in fleet workers would miss the default installation.
4. **Service tokens carry their name.** The orchestrator mints
   `svc: "orchestrator"` (`orchestrator/api/main.py:525`), the MCP server its
   own name (`mcp-server/mcp_server/tools.py:55`), agent-hub `svc: "agent-hub"`.
   All are signed with the one `AUTH_JWT_SECRET`, so the name separates code
   paths, not trust domains.
5. **Durable stores follow two patterns.** `RunStore` is SQLite and defaults
   to `/data/runs.db` outside dev (`_default_run_db`,
   `orchestrator/api/main.py:299`). `SignoffStore`, `ScheduleStore` and
   `SimulatorStore` are JSON files that stay in memory unless a variable
   names a path.
6. **Port-less participants exist.** A NATS subject or a Kafka topic
   (ADR-0006, ADR-0015) is reached through a broker. "Exact host and port"
   does not describe the target there.

### Defects in the platform found on the way

The brief lists five. All five are confirmed. The detail, the sizes and
three more leak sites are in "Phase 0" under Action items. They are fixed
first, each with a failing test before the fix, because a security module
must not store its evidence in a platform that leaks.

## Decision

Names: the module is `security`. A *security run* is a run of one or more
*checks* against targets named by one *authorisation record*. The result is
*findings*.

### Safety (phase 1, before any attack exists)

1. **One setting, off by default.** `PAYPROBE_SECURITY_MODULE` (default `0`),
   read by the orchestrator. When it is `0`, every `/security/*` route
   answers 404 and the portal shows no Security menu group (Decision 22).
   The 404 is the control: hiding the menu is for clarity only. The
   worker-side refusals of Decision 9 hold whatever the value is.
2. **Authorisation record.** Fields: `id`, `name`, `owner`, `environment`,
   `targets[]`, `techniques[]`, `test_card_ranges[]`, `not_before`,
   `not_after`, `limits`, `created_by`, `approved_by`, `approved_at`,
   `status` (`draft`, `approved`, `revoked`), `content_hash`.
   - A target is `{scheme, host, port}`. `host` is one host name or one IP
     literal. No wildcard, no range, no CIDR.
   - `techniques[]` holds check ids from the table below.
   - `not_after` is at most 30 days after `approved_at` (proposed value, to
     confirm).
   - An approved record is immutable. An edit creates a new draft.
   - `POST /security/runs` without a record that is approved, inside its
     window and not revoked answers 403.
3. **The resolved endpoint is checked, twice.**
   - The orchestrator resolves every target of the run after variables and
     the override matrix: connections, inline `url` values of `http` nodes,
     webhook `url` values and a relay's `upstream`. Each `(host, port)` must
     be in the record. A miss answers 403 and names the endpoint.
   - The orchestrator freezes a *scope*: run id, record id and hash,
     targets, techniques, test card ranges, limits, `not_after`, starter,
     approver. It signs the scope (S4).
   - The process that opens the socket verifies the signature, resolves the
     name, checks the address against the scope and connects **to that
     address**, so a DNS change between check and connect cannot leave the
     scope. One function does it: `payprobe_common/security_scope.py`
     `guard_connect(host, port)`.
   - A test walks the worker and `payprobe_common` sources and fails when a
     socket-opening call has no guard. A new adapter cannot skip it.
   - Inside a security run HTTP redirects are off. A 3xx is the answer the
     verdict sees.
   - Inside a security run only `tcp` (ISO 8583, header-echo) and `http`
     steps are allowed in the first release (S2). `code` nodes, `mcp`,
     `db_probe`, gRPC, NATS and Kafka steps are refused at start with 400.
4. **Unclassified means refused.** An environment gains `classification`:
   `test`, `production`, or absent. A security run needs `test`. Production
   has no override and no setting that adds one. The class is a necessary
   condition, not the fence: the fence is the exact host list on the record,
   approved by a second person. Setting or changing the class needs the
   `admin` role and a human token, and writes an audit row (S3).
   - The class is read from the registry record only.
   - A seeded environment (`ENV_SEED_DIR`,
     `scenario-service/api/main.py:218`), a bundled file the orchestrator
     falls back to (`_load_env_by_name`) and an inline environment are always
     unclassified, whatever the document says. The seeder drops the field.
   - No seeder reads `examples/security/`.
5. **Providers stay off limits.** A deny list of provider API hosts lives in
   code (`payprobe_common/security_scope.py`), because a rule that an
   operator can empty is not a rule. A record whose target matches the list,
   or resolves to the same address as a listed host, cannot be approved.
   `external: true` connections are refused as well. The Stripe, Adyen and
   PayPal simulators are the targets for provider cases.
6. **Roles, and a person.** `require_roles` and `caller_sub` move to
   `payprobe_common/auth_roles.py`. agent-hub imports them from there.
   - Create a record or start a run: `admin` or `operator`, human token.
   - Approve a record, accept a risk, resume after a stop: `security`
     (Q3), human token.
   - The approver is not the creator and not the starter. Compared by `sub`.
   - **Untrusted identity:** the module accepts loopback targets only
     (`127.0.0.0/8`, `::1`) when any of these is true: the caller has dev
     claims (no configured auth); `PAYPROBE_ENV` is a dev value; or
     `AUTH_JWT_SECRET` is the compose placeholder. In the last two cases a
     "human" token with any role can be minted by whoever read the
     repository (`orchestrator/api/auth.py:120` refuses the placeholder only
     outside dev), so roles prove nothing. This is also the only case where
     self-approval is allowed. The audit row says `dev: true`.
   - Both full compose files default to `PAYPROBE_ENV: dev`. An installation
     that wants to attack a host other than its own simulators must leave
     dev mode first.
7. **Limits and a stop.** A record carries `max_rps`, `max_requests` and
   `max_duration_s`. The code has ceilings a record cannot exceed: 50
   requests per second, 20,000 requests, 1,800 seconds (proposed values, to
   confirm). `POST /security/stop-all` stops every security run and only
   what those runs started (invariant 5). After it, starts answer 409 until a
   `security` role holder resumes. Any authenticated human may stop.
8. **Append-only audit.** Table `security_audit`: `seq`, `ts`, `actor`,
   `roles`, `action`, `object`, `object_hash`, `detail`, `prev_hash`,
   `row_hash`. There is no update or delete path in the store or the API.
   Each row hashes the previous one, and `GET /security/audit/verify` walks
   the chain. Recorded: record created, approved, revoked; class changed; run
   started, stopped; stop-all, resume; risk accepted; finding status changed.
   Cost: one insert per human action, none per request.
9. **Attack options work only under a valid scope.** A new attack option
   (the list is the "technique" column below) checks for a verified scope
   that lists its technique, in the worker, at the point of use. Without one
   the step fails with `scope_required`. Because every entry point runs the
   same worker code, this covers runs, load runs, the playground, saved
   simulators, networks, schedules and workflow `run` nodes by construction.
   The orchestrator also answers 400 at validation on each of those entry
   points, so the user sees the reason before anything starts.
   - **Unchanged:** the proxy `_mutate` rule, the chaos `malformed` modes and
     the webhook `malformed` fault stay as they are. They act on PayProbe's
     own simulators and proxies, and gating them would change behaviour for
     an installation that never turns the module on.
10. **No model starts traffic or decides a gate.**
    `agent_toolkit.REGISTRY` and the MCP registry get no tool that starts or
    stops a security run, approves a record, accepts a risk or changes a
    finding's status. A test asserts the absence by name. The human-token
    rule of Decision 6 refuses a service credential anyway. Findings come
    from verdict code only. insight-service is not consulted.

### Data

11. **Test cards only.** The scope carries `test_card_ranges[]`, copied by
    value from BIN ranges the owner registered in test data and named on the
    record, so the approver sees them. Before a send inside a security run,
    the worker checks every card-number-shaped value after variables are
    resolved: DE 2, DE 35 and DE 45, EMV tags `5A` and `57`, and a Luhn scan
    of HTTP bodies. A value outside the ranges fails the step, stops the run
    and records kind and location, never the number. Cost: one scan of the
    outbound payload per request, inside security runs only.
12. **One redactor.** `payprobe_common/redact.py` is the only place that
    decides what may be stored. It replaces `capture.redact_values`
    (`worker/adapters/tcp/capture.py:78`), which moves there.
    - Card numbers: masked to first 6 and last 4, found by field (DE 2,
      known JSON keys) and by value (12 to 19 digits, Luhn-valid).
    - PIN, PIN block, CVV, track data and keys: removed, not masked. The
      stored form is the marker `[removed:<kind>]` with no length.
    - ADR-0018 recognises a masked value by a `*` in it
      (`worker/adapters/tcp/replay.py:149`). `_is_masked` learns the marker
      in the same change, or a removed field would become a baseline
      assertion.
    - Secret-named keys: `is_secret_key` from `payprobe_common/crypto.py`.
    - One test file with one case per data class.
13. **The leak scanner stores location and kind.** A hit is
    `{where, kind, count}`: `where` is a step id plus a JSON path, a DE, a
    header name or a line number. Never the value, not even masked.
14. **Keys.** A security run uses keys by `${key.NAME}` reference
    (ADR-0013). Key material never enters a finding, a log line or a report.
15. **Nothing ships installed.** Example records, example targets and the
    safe and unsafe simulator presets live under `examples/security/`. A
    fresh installation has no record, no range, no finding and no preset.

### Findings, evidence and the gate

16. **Finding.** `id`, `run_id`, `check`, `target`, `severity` (`critical`,
    `high`, `medium`, `low`), `evidence` (redacted), `status`, `owner`,
    `fingerprint` (check + target + case, so a repeat run updates one
    finding), `retest_run_id`, `retest_result`, `relates_to`.
    Each check also carries fixed texts in code: what the failure means and
    how to fix it, per case. The API returns them with the finding. People
    write these texts in the repository. No model writes or changes them.
17. **Status.** `open` to `fixed` is a person's claim. `fixed` to `verified`
    happens only when a retest run of the same check on the same target
    passes. A failed retest returns the finding to `open`. `risk_accepted`
    needs a `security` role holder, a reason and an expiry of at most 90
    days (proposed value, to confirm). After the expiry the finding is `open` again.
18. **Security gate.** `evaluate_gates` gets a `security` gate, applied only
    when `GatePolicy.require_security` is true (default false, so existing
    sign-offs do not change). It fails when a `critical` finding for the
    run's environment is `open` or `fixed`. It fails when the policy requires
    it and no security run exists. A skipped check is listed as `skipped`,
    never as passed. The orchestrator passes findings in as data: the gate
    function stays pure.
19. **Evidence.** A security run's summary and findings are frozen through
    `SignoffStore`, covered by `content_hash`.
    `report_service.provenance.verify_content_hash(doc)` and
    `GET /signoffs/{sid}/verify` are new: nothing verifies the hash today.
20. **PCI DSS wording.** A check may carry `relates_to` with a requirement
    number. The report says "relates to requirement N". It never says
    compliant, certified or passed PCI. Each mapping is checked against the
    text of the standard before it ships. A check with no supported mapping
    ships with none. Candidates, written from memory on 2026-12-26 and
    **not** yet checked against the text: check 9 with 3.3.1 and 3.4.1,
    check 10 with 4.2.1, check 6 with 7.2.
21. **Storage.** Records, findings and audit live in one SQLite file,
    `SECURITY_DB`. The four compose files with an orchestrator `/data` mount
    set `SECURITY_DB: /data/security.db` explicitly, as they do for `RUN_DB`.
    The `_default_run_db` rule alone would repeat defect 5: those files
    default to `PAYPROBE_ENV: dev`, where the rule gives `:memory:`. With the
    module on and `SECURITY_DB` in memory, the orchestrator logs one WARNING
    at start (S5).

### The portal: a Security menu group

22. **The module is an optional part of the platform, shown as its own menu
    group.** Decided by the owner on 2026-12-26. It replaces "one portal
    page near Resilience" from the brief.
    - *Optional* means: one setting (Decision 1), one backend folder
      (`orchestrator/api/security/`, one `include_router`), one portal
      folder (`packages/portal/src/app/security/`, loaded lazily), one menu
      group. There is no plugin loader in the repository (checked by search
      on 2026-12-26) and this ADR adds none (S8).
    - The group is called **Security**. It sits after Load Testing in
      `core/nav.model.ts` and follows the Agents group: one route matcher,
      one page with tabs, each entry a deep link. Proposed entries:

      | # | Entry | Route | What a person does there |
      |---|---|---|---|
      | 1 | Overview | `/security` | Sees every environment: its class, valid records, last security run, open findings by severity, state of the security gate. Holds the stop-all button |
      | 2 | Authorisations | `/security/authorisations` | Creates a record, approves it, revokes it |
      | 3 | Runs | `/security/runs` | Starts a run from an approved record, watches it, stops it |
      | 4 | Findings | `/security/findings` | Reads the evidence and the fix text, marks fixed, starts the retest, accepts a risk |
      | 5 | Audit | `/security/audit` | Reads the audit rows and verifies the chain |

    - The environment class (Decision 4) is set on the existing Environments
      page. The Overview links to it.
    - How the portal learns the setting: `NAV` is a static list today,
      filtered only by `adminOnly` (`layout/sidenav.component.ts:146`).
      `NavItem` gets `module?: string`. The orchestrator gets
      `GET /modules`, which answers `{"security": true}` or
      `{"security": false}` from the setting and probes nothing. The sidenav
      hides a group whose module is off, and a route guard sends `/security`
      to the dashboard. `/status` is not used for this: it probes every
      service with a three second timeout each.
    - Role checks stay on the server (Decision 6). The page hides a button
      the caller's roles do not allow, and the server refuses anyway.
    - Each tab ships with its in-app guide.
    - The Overview only shows data the module already holds: records, runs,
      findings. It scans nothing and discovers no hosts.

### The ten checks

Each check has an attack, a verdict made by code, and a simulator with a
safe and an unsafe mode. The suite proves that each check passes against the
safe mode and fails against the unsafe mode.

| # | Technique id | Attack | Passes when | Simulator, safe / unsafe | Phase |
|---|---|---|---|---|---|
| 1 | `mac_tamper` | Step option `tamper_after_mac`: build the MAC, then change a field, send | The host does not approve, or closes | ISO 8583 responder, MAC verify on / off | 2 |
| 2 | `frame_fuzz` | Seeded field-aware changes: wrong length indicator, bitmap bit without data, letters in a numeric field, truncated frame | A normal request sent after each frame gets a normal answer in time | Responder that drops bad frames / one that stops answering | 3 |
| 3 | `duplicate` | Two identical requests released together | One approval, or the second is answered as a duplicate | Responder with a duplicate table on / off | 3 |
| 4 | `cryptogram_replay` | The same ARQC and ATC sent twice | The second is declined | VISA simulator with ATC history on / off (new) | 3 |
| 5 | `webhook_forgery` | Signature missing, wrong secret, old timestamp, same delivery twice, amount changed after signing (body stays valid JSON) | Every forged delivery is refused, and the state probe shows no change | Example receiver that verifies / does not | 2 |
| 6 | `cross_tenant` | Two identities. Identity B reads, changes and refunds each object identity A created | 401, 403 or 404 and none of A's data in the body. Any 2xx or 3xx fails | Provider simulators, tenant check on / off | 2 |
| 7 | `idempotency_conflict` | Same idempotency key, different body | The second request is refused | Provider simulators with a key store (new) on / off | 3 |
| 8 | `card_testing_burst` | Many authorisations with different test cards at the allowed rate | Declines or 429 answers start within `limit_within_s` | Responder with a velocity limit on / off | 4 |
| 9 | `data_leak` | Scan every answer of the run, and log text the operator submits | Nothing found | Provider simulator that masks / echoes the full number | 2 |
| 10 | `tls_policy` | Handshake probe: versions, cipher, certificate dates, chain, host name | The result matches `tls_policy` on the connection | Test listener with a strong / weak configuration | 4 |

Notes that bind the build:
- Check 5: the security run sends the forged deliveries itself, as a step
  under the scope, using the signing helpers of `http/webhooks.py`. The
  `WebhookEmitter` inside a long-running simulator holds no scope and gets no
  attack mode. Without a state probe the check reports the refusal and marks
  the state part `skipped`.
- Check 9 also adds the step assertion operator `not_contains`.
- Check 10 reports a version the local TLS library cannot offer as
  `skipped`, never as passed.
- Check 8 runs through the load path, so load workers carry and enforce the
  scope. That is why phase 1 covers them.

### Phases

One branch and one PR per phase. All behind `PAYPROBE_SECURITY_MODULE`.

| Phase | Content | Exit test |
|---|---|---|
| 0 | The five platform fixes | Each failing test passes |
| 1 | Safety: Decisions 1 to 10, storage, no attack; the Security menu group with Overview, Authorisations and Audit (S7) | Every refusal in "Done means" of the brief is a test |
| 2 | Checks 1, 5, 6, 9; findings; security gate; the Runs and Findings entries | Safe passes and unsafe fails, per check |
| 3 | Checks 2, 3, 4, 7 | Same |
| 4 | Checks 8, 10 | Same |
| 5 | An agent that proposes a plan from past findings | Built only if it finds something the fixed checks did not, measured on the findings of phases 2 to 4 |

## Questions for the owner

### Q1. How does a security run start?

- **Option 1 (recommended): from the orchestrator, with an authorisation
  record.** `POST /security/runs` names a record. Pro: one place enforces,
  and it works without agent-hub and PostgreSQL. Con: the orchestrator gains
  its first role checks and its own approval step.
- **Option 2: only as a workflow `run` node below an approval.** Pro: reuses
  the approvals inbox of ADR-0020. Con: needs agent-hub. `POST /runs` stays
  reachable directly, so the orchestrator must enforce anyway. An approval
  per run does not name hosts.
- **Option 3: both.** The orchestrator enforces (option 1), and a later ADR
  adds `kind: security` to `run` nodes, naming a record by id. Pro: nightly
  retest inside a workflow. Con: more surface before the first finding.

Recommendation: option 1 now. Option 3 is the upgrade path and changes
nothing in option 1.

### Q2. May a scheduled security run start without a person present?

- **Option 1 (recommended): no, in the first release.** `/schedules`
  refuses a security run. Pro: every start has a named person. Con: no
  nightly retest.
- **Option 2: yes, when the record says `unattended: true`.** The approver
  sees the flag and the window. Pro: nightly retest. Con: an approval that
  outlives its moment, up to 30 days.
- **Option 3: a schedule prepares the run, a person releases it.** Pro: no
  unattended traffic. Con: needs the approvals inbox (Q1 option 3).

Recommendation: option 1. Revisit after phase 2, with real findings to
retest.

### Q3. Who may approve, and is self-approval allowed locally?

- **Option 1 (recommended): a `security` role approves; never the creator
  or the starter; self-approval only on a stack whose identities are
  untrusted (Decision 6), loopback only.** Pro: an `admin` cannot approve their own attack without giving
  themself a second role, which is a visible act. Con: one more role to
  assign.
- **Option 2: any `admin` approves, same two-person rule.** Pro: no new
  role. Con: on a small team every user is `admin`, so the rule means "any
  second person".
- **Option 3: a setting allows self-approval on any installation.** Pro:
  works for one person. Con: one environment variable removes the control.
  Rejected.

Recommendation: option 1.

One consequence to decide with it: under Decision 6 a stack in dev mode
(`PAYPROBE_ENV=dev`, the compose default, and the demo host's setting) can
attack loopback targets only, with self-approval. The alternative is to let
a dev stack attack any host on an approved record. It is not recommended:
in dev mode nothing proves who approved.

### Sub-decisions the code forces

| # | Decision | Options | Recommended |
|---|---|---|---|
| S1 | Where the scope is enforced | (a) orchestrator only; (b) fleet workers only; (c) one guard in `payprobe_common`, called wherever a socket opens, with a source-walking test | (c). (a) cannot see a DNS change. (b) misses in-process runs |
| S2 | Step kinds inside a security run | (a) all; (b) `tcp` and `http` only at first; (c) add NATS and Kafka with a `(broker, subject)` target | (b). A broker target needs its own rule, and no check in the table needs one |
| S3 | Who sets the environment class | (a) anyone who can save an environment; (b) `admin`, human token, audited | (b). scenario-service gets its first role check, on that one field |
| S4 | Key that signs the scope | (a) derived from `PAYPROBE_SECRET_KEY`: no new setting, but load workers would hold the key that decrypts the registries; (b) `PAYPROBE_SCOPE_KEY`, held by the orchestrator and the worker roles only; (c) a key pair | (b). Unset: the orchestrator makes a key at start, scopes verify in its own process only, and fleet workers refuse. A single-host installation needs no configuration |
| S5 | Storage | (a) JSON files like `SignoffStore`; (b) SQLite like `RunStore`, path set in compose; (c) PostgreSQL | (b). Append-only audit needs inserts, not a file rewritten per row. No new container |
| S6 | Where test card ranges come from | (a) a list in code; (b) registered BIN ranges, named on the record and frozen at approval | (b). A fresh installation stays empty, and the approver sees the ranges |
| S7 | When the screens ship | (a) all five entries in phase 2, as the brief's one page did: phase 1 is API only; (b) phase 1 ships the group with Overview, Authorisations and Audit, phase 2 adds Runs and Findings | (b). A person can then approve a record, set a class, stop all and read the audit on screen before any attack exists. Cost: phase 1 grows by portal work, size M |
| S8 | What "plugin" means | (a) an optional module: one setting, own folders, own menu group; (b) a plugin system that loads separately installed modules | (a). Nothing in the repository loads plugins today. (b) is its own ADR and would delay the first finding |

## Options considered

### Option A: a module in the orchestrator, enforced by a signed scope (chosen)

- Pro: one decision point, enforcement where the socket opens, works on the
  default single-host installation.
- Con: `orchestrator/api/main.py` is 7,700 lines already. The module goes in
  its own files (`orchestrator/api/security/`), with one `include_router`.

### Option B: a new `security-service` container

- Pro: clean boundary, own database.
- Con: it cannot enforce: the worker code that opens sockets runs in the
  orchestrator and the fleet. A new container, a new port, two health
  panels, for a service that would only forward.

### Option C: security checks as ordinary scenarios plus a certification pack

- Pro: no new run kind. Assertions and gates exist.
- Con: no authorisation record, no scope, no findings with a retest. Any
  scenario could then carry an attack option at any target. This is what
  the brief rules out.

### Option D: wrap an external scanner

- Pro: known tools for TLS and HTTP.
- Con: no ISO 8583, MAC, cryptogram or webhook-signature knowledge. A new
  dependency whose traffic the scope guard cannot see.

### Option E: do nothing

- Pro: no new surface.
- Con: the platform already holds every building block except the safety
  layer, and the five defects below exist either way.

## Trade-off analysis

| | A: orchestrator module | B: new service | C: scenarios only |
|---|---|---|---|
| Enforced where the socket opens | Yes | No, it forwards | No |
| Works without agent-hub and PostgreSQL | Yes | Yes | Yes |
| Record that a target may be tested | Yes | Yes | No |
| Findings with a retest | Yes | Yes | No |
| New containers | 0 | 1 | 0 |
| Per-request cost outside security runs | 0 | 0 | 0 |
| Per-request cost inside | One scope check per connect, one payload scan per send | Same plus a hop | None |

## Consequences

Easier: a release decision can require a security gate. A finding has an
owner, a status and a proof of the fix. A reviewer can read who allowed an
attack on which host.

Harder:
- Reviewers hold three more rules: every socket-opening call has the guard;
  every new attack option checks the scope; nothing stores a payload without
  the redactor.
- The orchestrator and scenario-service get their first role checks. An
  installation whose users all hold only `operator` cannot approve until
  someone holds `security`.
- Fleet installations get one more secret (`PAYPROBE_SCOPE_KEY`).
- "Human token" means a token without `svc`, `static` or `act`, under one
  shared HS256 secret. Any service that holds `AUTH_JWT_SECRET` could mint
  one. The rule separates code paths. It is not a second trust domain.
- Phase 0 changes what `GET /connections` returns. Any script that read a
  password from that route stops working, by design.
- The portal gets its first menu group that depends on a server setting. A
  later optional module should reuse `module` on `NavItem` and
  `GET /modules`, not add a second way.

Revisit when: a second orchestrator replica must share stop-all state (it is
per process plus the database row); a check needs a broker target (S2); a
nightly retest is wanted (Q2); the orchestrator gets roles everywhere (item
9), at which point Decision 6 becomes the general rule.

**Out of scope here:**
- Exploits for known CVEs, credential guessing against real accounts,
  denial of service, evasion of detection, and scanning for hosts.
- Any target in an environment that is not classified `test`.
- Real provider sandboxes and live provider APIs.
- TLS interception in the proxy (ADR-0008).
- A compliance statement of any kind.
- A plugin system that loads separately installed modules (S8).
- Finding security problems the ten checks do not test for: the Overview
  shows results, it does not scan.
- `kind: security` on workflow `run` nodes (Q1 option 3, a later ADR).

## Action items

### Phase 0: fix the platform first (after acceptance, before phase 1)

Each item starts with a failing test. Sizes: S up to a day, M a few days,
L a week or more. One branch and one PR per fix is recommended (one PR per
concern); items 3, 4 and 5 are small enough to share one if the owner
prefers.

1. [x] **Connections and environments are returned with their secrets.
   Confirmed 2026-12-26.** `scenario-service/api/main.py:696`, `:703`,
   `:1415`, `:1422` return the store's plaintext documents. Shown by a
   probe that ran the app with a test client: a saved `api_key` came back in
   clear from the connection list route and from the environment by-name
   route. The connection by-name route was confirmed by reading (`:703` to
   `:710`): the probe's GET used the wrong key and got a 404. The probe wrote
   four store files under `packages/`, deleted the same minute. The MCP tools
   are `get_connection` (`mcp-server/mcp_server/tools.py:115`) and
   `get_environment` (`:2024`). **Size M to L** (four to six days). The fix has seven parts:
   - mask in the four read routes with `mask_doc`, and keep the stored value
     on `PUT` with `merge_masked` (both exist in `payprobe_common/crypto.py`
     and are used only by `simulator_store.py`);
   - `merge_masked` returns the mask itself when nothing is stored at that
     path (a clone, a rename, a new name). The `PUT` answers 400 there, with
     its own test, or a mask is saved as the password;
   - material routes `/connections/{name}/material`,
     `/connections/material` and `/environments/{name}/material`. Allowed:
     `svc: "orchestrator"`, a token with an `act` claim, `static` and `dev`.
     Refused: user tokens and every other `svc`, the MCP server included;
   - *known gap, to write in `SECURITY.md`:* with `API_TOKEN` the
     orchestrator and the MCP server present the same static bearer
     (`_service_auth_header`, `orchestrator/api/main.py:517`), so the route
     cannot tell them apart. The MCP tool code never calls it. JWT mode is
     the mode that separates them;
   - move the orchestrator's 23 reads (`_http_get_json` on `/connections`
     and `/environments`) to the material routes through one helper;
   - *third leak, not in the brief:* orchestrator `GET /environments/{name}`
     (`orchestrator/api/main.py:7113`, MCP `resolve_environment`) returns the
     resolved environment in clear. Mask it;
   - the portal sends the edited connection inline to `POST
     /connections/test` (`connections.service.ts:191`). The orchestrator must
     replace masks with the stored values by connection name, or Test fails
     after the fix;
   - the agent journal reads its `before` through `RestBackend`
     (`agent_toolkit.py:764`, `:781`) under the on-behalf-of token
     (`agent-hub/agent_hub/main.py:176`: `act`, no `svc`). A masked `before`
     would restore masks and break invariant 2. So `RestBackend` reads
     connections and environments from the material routes, which is why
     `act` is allowed above. Nothing changes for the model: `scoped_dispatch`
     masks every result, and the journal is encrypted at rest.
   - *Found on the way, own test:* the in-process assistant calls `dispatch`
     (`scenario-service/api/agent.py:95`), which does not mask. A connection
     secret can reach the LLM provider. `mask_secrets` runs only in
     `scoped_dispatch`.
   - Open choice: no flag is proposed for this fix, because a flag that
     returns secrets is the defect. Rollback is a revert.

   *Built 2026-12-26. Found while implementing:*
   - *A mask is a reference, not a placeholder.* `merge_masked` matches by
     position, so a clone, a rename or a reordered list loses or mixes
     secrets. The fix resolves a mask by its fingerprint against every secret
     the same store holds (`secret_index`, `unmask_doc` in
     `payprobe_common/crypto.py`). A copy under a new name and a reordered
     list keep their secrets. A mask with no stored secret, or with two
     behind one fingerprint, is a 400 that names the field.
   - *A mask resolves only in a secret-named field.* The first version
     resolved a mask anywhere. A writer could save the mask of a stored
     secret into `description` and read the secret back. Found in review,
     shown by a failing test, closed the same day: the 400 covers it.
   - *The routes are `/material/connections`, `/material/environments` and
     `/material/nats-servers`*, not the suffix form above. A connection can
     be named `material`, so `/connections/material` was ambiguous.
   - *`svc: "payprobe-assistant"` is allowed on the material routes*, beside
     `orchestrator`. The assistant inside agent-hub journals under its
     service token when no user is behind the call.
   - *NATS servers and the four `/admin/migrate/*` routes are masked too.*
     Neither is in the brief. The sweep test that reads every GET route with
     a canary secret found `GET /admin/migrate/collisions`. NATS servers hold
     `password`, `token` and `nkey_seed`.
   - *The orchestrator moved through one function.* `_http_get_json` rewrites
     a registry URL to its material route. A 401 or 403 there is an error in
     the log and a 502 for the caller, never a silent fall back to a bundled
     environment file. A scenario-service from before this change answers 404
     for the route, and the orchestrator then reads the old URL.
   - *An adapter is never built from a mask.* `AdapterRegistry._config_for`
     refuses a configuration that holds one and names the field
     (`worker/tests/test_masked_config_refused.py`).
   - *`dispatch` masks for both assistants.* The journal reads its `before`
     through `get_connection_material`; the tools read the masked route.
   - *`${...}` references are shown as they are.* A reference names where a
     secret lives.
   - *The portal renames by writing first and deleting last.* The other order
     deletes the record that the masks point at. The Connections export now
     holds masks.
   - *The portal was read end to end for other senders* (2026-12-26, by
     reading, nothing run): no call forwards a registry document to the
     runtime except Test. Everything else sends a name or an id.
   - *Two visible changes for an operator:* a NATS `creds` file path is a
     secret-named field, so it reads as a mask once saved. A bundled
     environment file that holds a literal secret cannot be cloned into the
     registry without typing that secret again: the save answers 400 and
     names the field, because the registry never stored it.
   - *Not changed:* the simulator store still uses `merge_masked` (a mask
     with nothing stored is saved as the value); the assistant session store
     holds the clear `before` of a journal entry, as before.
   - *Test connection puts the mask back in its answer.* It resolves a mask
     for any caller, and an adapter quotes its configuration when it fails
     (a creds path, a DSN); the wire journal shows the first bytes sent.
     Every value that was resolved from a mask is replaced in the answer,
     in text and in hex. Found in review, failing test first.
   - *Test resolves a mask only for a person* (owner decision, 2026-12-26):
     a signed-in user, a dev stack, or the static bearer, which cannot tell
     callers apart. The MCP server and an on-behalf-of token get a refusal
     that says so, before any adapter is built. They can still test a
     configuration whose values they send themselves.
   - *What masking does not stop:* a user who may write a connection or call
     Test can aim a stored secret at a host of their choice, and a service
     that may write a connection can save one that does. Masking stops
     reading, not use. Written in `SECURITY.md`.
   - *The two sweeps and their reach.* scenario-service: every GET route
     of the three kinds, with stored canary secrets. Orchestrator: every GET
     route that needs no run id, with a canary registry, one running
     simulator and one running participant built from a clear
     configuration. Routes that need a run id, a load run id or a sign-off
     id are not swept (13 routes); a run record stores the environment name
     and host and port per target, not the configuration (read, not swept).
   - *Tests:* `scenario-service/tests/test_secrets_masked.py` (25),
     `test_agent_masked_tools.py` (5), `orchestrator/tests/
     test_registry_material.py` (29), `worker/tests/
     test_masked_config_refused.py` (4), four in `payprobe-assistant/tests/
     test_assistant_tools.py`, one in `mcp-server/tests/test_registry.py`.
     The two files first named `*_secrets.py` were invisible to git
     (`.gitignore` line 26) and were renamed.
2. [x] **Traces keep clear message data. Confirmed 2026-12-26 by reading**
   (assessment item 4). `worker/adapters/flow_mixin.py:148` (`_trace_request`)
   and `:191`, `:205` (`calls[].request` and `.response`);
   `tcp/proxy.py:431` to `:470` (`_record_relay_trace`);
   `http/flow_responder.py:75`, `nats/flow_responder.py:74`,
   `kafka/flow_responder.py:73` (whole bodies). `orchestrator/api/main.py:3996`
   returns them. Two more sites: fleet hosts ship the same records to the
   bus, so clear card numbers reach Redis; `GET /simulators/{sid}` returns
   `r.received[-50:]` (`main.py:2988`, `:3002`, `:4075`). **Size M.** `redact_values` knows ISO
   8583 DEs only, so HTTP, NATS and Kafka bodies need the by-value redactor
   of Decision 12. Redact in `_record_trace` and in `_record_relay_trace`, so
   no trace holds clear data. `received` exists on the TCP, HTTP, NATS and
   Kafka responders. Redact it at the append when no rule and no test reads a
   clear value from it; otherwise at the three API reads. The failing test
   decides, and the item says which was done.

   *Built 2026-12-26. Found while implementing:*
   - *`received` is redacted at the three API reads* (`_recent_requests`),
     not at the append: rules and flows answer from the clear record.
   - *Traces are redacted where they are recorded*: `_record_trace` for the
     TCP, HTTP, NATS and Kafka flow listeners, `_record_relay_trace` for the
     proxy. A fleet host ships the redacted record.
   - *One redactor*, `payprobe_common/redact.py`. The capture buffer and the
     Playground history now call it; their own field lists are gone.
   - *Beyond ISO 8583 fields it knows:* card numbers by value (12 to 19
     digits, Luhn), track 1 and track 2 in text, JSON carried as text,
     form-encoded bodies, host-command frames (`data` and `raw` masked
     whole, since a PIN block or a key in free text cannot be recognised),
     the HSM adapter's parsed `key`, payment key names with a direction
     (`src_zpk`), credential headers.
   - *Limits, written in the module:* a card number inside a longer run of
     digits (a hex dump as text) is not found by value. A 12-digit value
     under `rrn` and a number under a time-named key skip the by-value rule,
     or one reference number in ten would be masked.
   - *Not changed:* run step results (`request_payload`, `response_payload`
     in the run record) are stored as executed. A scenario author reads them
     to debug an assertion. Phase 1 decides this for security runs
     (Decision 12). The proxy capture keeps raw bytes only when `store_raw`
     is set, as before.
   - *Playground: one visible change.* Its history was already masked and a
     saved scenario is built from history. The one redactor masks more than
     the old list did (keys, HSM command data), so a saved HSM or crypto
     step can hold stars. The save response and the scenario description
     now name those fields. Re-fire is not affected: it sends the payload
     kept in memory.
   - *Tests:* `worker/tests/test_redact.py` (32), `test_trace_redaction.py`,
     `orchestrator/tests/test_recent_requests_redacted.py`, one in
     `orchestrator/tests/test_playground.py`.
3. [x] **`matches` always fails. Confirmed 2026-12-26 by reading**
   (assessment item 48). `Operator` allows it
   (`scenario-service/models/scenario.py:18`).
   `worker/adapters/base/base_adapter.py:99` has no `matches` key, so the
   `KeyError` is caught at line 121 and the assertion is false.
   `runner._compare` (`worker/engine/runner.py:130`) implements it for
   conditions. **Size S.** Add the operator, with an invalid pattern failing
   the assertion.
   *Built 2026-12-26:* `re.search`, as `runner._compare` does. A missing
   value and an invalid pattern fail the assertion.
   `worker/tests/test_assertion_matches.py` (6).
4. [x] **Sign-off approval checks no role. Confirmed 2026-12-26 by reading**
   (part of assessment item 9). `orchestrator/api/main.py:5527` records
   `_principal(request)` and checks nothing. A service token is recorded as
   approver `orchestrator` or `service`. `POST /runs/{run_id}/certify`
   (`:5448`) is open in the same way. **Size S**, plus the move of
   `require_roles` to `payprobe_common` that phase 1 needs anyway. Approve
   needs a human token with `admin` or `operator` (to confirm). Dev claims
   still pass: that is the documented dev behaviour.
   *Built 2026-12-26. Found while implementing:*
   - `require_roles(..., human=True)` refuses a service token, the static
     bearer and an on-behalf-of token (`act`): an agent acting for a user is
     not that user approving.
   - The MCP tool `approve_signoff` is removed. It could only get a 403, and
     no model decides a gate. `list_signoffs` and `get_signoff` stay.
   - *Certify needs `admin` or `operator` from a user* (owner decision,
     2026-12-26). A platform service token still certifies, so the MCP
     `certify_run` tool works and can pass its own thresholds: certify
     freezes a report and approves nothing. Whether a model may certify at
     all is a question for phase 1, where the security gate is built.
   - `orchestrator/tests/test_signoff.py` (31).
5. [x] **Sign-offs are lost with the container. Confirmed 2026-12-26.**
   `orchestrator/api/main.py:329` defaults `SIGNOFFS_FILE` to `:memory:`.
   None of the four compose files with an orchestrator and a `/data` mount
   sets it (`infra/docker/docker-compose.yml`, `.hub.yml`, `.minimal.yml`,
   `deploy/docker-compose.yml`). `docker-compose.dev.yml` is an overlay
   without a data volume, and `.mock.yml` has no orchestrator.
   `SCHEDULES_FILE` has the same gap. **Size S.** The fix is the line
   `SIGNOFFS_FILE: /data/signoffs.json` (and `SCHEDULES_FILE`) in the four
   files. A default path in code is not enough: the compose files default to
   `PAYPROBE_ENV: dev`, where the `_default_run_db` rule gives `:memory:`.
   The test reads the four files and fails when an orchestrator with a
   `/data` mount lacks the variable.
   *Built 2026-12-26:* both variables in the four files.
   `orchestrator/tests/test_compose_persistence.py` (6). An installation
   that already runs gets the files on its next `docker compose up`; what
   was only in memory before that is gone, as it always was.

### Phase 1: safety

Built 2026-12-26 on `feat/adr-0021-phase-1`, behind `PAYPROBE_SECURITY_MODULE`
(default `0`). No attack exists yet: a security run of this phase sends saved
scenarios as they are, inside the fences.

1. [x] `payprobe_common/auth_roles.py`: `require_roles`, `caller_sub`;
   agent-hub imports them. Test: the agent-hub suite is unchanged.
   *Landed with phase 0 item 4 (2026-12-26): agent-hub 272 passed, as before.*
2. [x] `payprobe_common/security_scope.py`: scope model, sign, verify,
   `guard_connect`, provider deny list, loopback rule.
   *Found while implementing:*
   - *The scope travels inside the run's environment as `_security_scope`.
     `AdapterRegistry` verifies it once and binds it to every adapter it
     builds. An environment that already carries the key is refused by every
     ordinary entry point.*
   - *Fail-closed needs two signals. A security run also sets a marker for
     the whole task tree (`security_scope.active`). A socket opened inside a
     security run by code that holds no scope is refused (`guard_unscoped`),
     so a forgotten hand-over cannot connect.*
   - *Stricter than Decision 3: the addresses of every target are resolved
     once, at approval, and frozen on the record. The guard connects only to
     a frozen address. A name that resolves elsewhere later stops the run
     with `dns_changed`. To follow a host that moved, revoke the record and
     approve a new one.*
   - *A scope names its run. The engine refuses a scope signed for another
     run id.*
   - *HTTP inside a security run: the guard sits in the connection layer
     (the httpcore network backend), redirects are off and proxy settings of
     the process environment are not read (`trust_env=False`).*
3. [x] `payprobe_common/redact.py` (lands in phase 0 item 2; phase 1 adds the
   never-store classes and the outbound card-range check).
   *Found while implementing:*
   - *PIN, PIN block, CVV, track data, payment keys and HSM command data are
     no longer starred. The stored value is `[removed:<kind>]` (`pin`,
     `pin_block`, `cvv`, `track`, `key`, `hsm_data`), which has no length.
     Expiry, the extended PAN, DE 53, secret-named keys and credential
     headers keep the star mask. This is the one redactor, so it changed for
     every installation, with the module on or off: 19 assertions of
     existing tests that expected stars were changed to the marker
     (`worker/tests/test_redact.py`, `test_capture.py`,
     `test_trace_redaction.py`, `orchestrator/tests/test_playground.py`).*
   - *A removed value never becomes a baseline assertion (ADR-0018), and the
     Playground "saved as a scenario" warning names marker values too.*
   - *Found by the wider leak test: text that holds a payload cannot be
     redacted by field. Inside a security run the worker therefore keeps no
     frame bytes (the TCP wire journal, the wire log and `raw_log` hold sizes,
     message types and the response code, no hex), drops the trace's request
     and response lines (JSON text cut at 400 characters) and redacts the
     expected and actual value of an assertion by its field path
     (`redact.redact_at`). The HTTP client's logger prints the whole URL of
     every request: a filter masks card numbers in it
     (`redact.mask_cards_in_logger("httpx")`), for every run.*
   - *Not changed for ordinary runs: their wire journal, wire log and
     `raw_log` still hold the frame as hex, as the TCP adapter documents.*
   - *`check_cards` runs on the request a step asked for and again on the
     message as built. A card number outside the record's ranges stops the
     run with `card_out_of_range`. The error names the place, never the
     number. A record with no range stops at the first card number.*
4. [x] `orchestrator/api/security/`: `store.py` (three tables), `routes.py`
   (records, approve, revoke, runs, stop-all, resume, audit, audit verify),
   `resolve.py` (endpoint resolution over connections, `http` nodes, webhook
   urls, relay upstreams).
   *Found while implementing:*
   - *Tables: `security_records`, `security_runs`, `security_audit`. SQL
     triggers refuse an update or a delete of an audit row, a change of an
     approved record and the delete of a record.*
   - *The stop latch and the class of an environment have no table. Each is
     the last audit row of its kind, so neither can change without its row.*
   - *`resolve.py` covers connections and inline `url` values of `http`
     nodes only. A webhook step and a relay are not allowed step kinds in a
     security run (S2), so they are refused at start and never resolved.*
   - *The approved record also holds `environment_uid` and `untrusted`,
     inside the hashed content.*
   - *`add_run` checks the latch, the record and the class again inside the
     transaction that writes the run, so a revoke or a class change during a
     start wins.*
   - *`POST /runs/{id}/cancel` (the ordinary route) may stop a security run
     from any credential, because stopping is the safe direction. It writes
     a `run_stopped` audit row with the caller. A stop with no caller is
     audited as `system`.*
   - *Roles as built. Create a record, start a run: `admin` or `operator`.
     Approve, resume: `security`. Revoke a record, stop one run: `admin`,
     `operator` or `security`. Stop all: any signed-in person. Set a class:
     `admin`.
     Every one needs a person: a service token, an on-behalf-of token, the
     static bearer and a token without `sub` get 403. Revoke and stop-one
     were not in Decision 6: they were given to all three roles because
     they only take permission away. Confirmed by the owner on 2026-12-27,
     with the audited `POST /runs/{id}/cancel` above.*
   - *Free text of a record (name, owner) and the reason of a class change
     pass `redact_text` before they are kept, since those rows are never
     deleted. The error text and the summary of a security run are redacted
     as well.*
5. [x] `classification` on environments, with the role check and audit row
   in scenario-service, and the field on the Environments page.
   **Built differently on 2026-12-26. Confirmed as built by the owner on
   2026-12-27.**
   *Found while implementing, and different from Decision 4 and S3:*
   - *The class is set with `PUT /security/environments/{name}/classification`
     on the orchestrator, not on scenario-service. The role check (`admin`,
     a person) and the audit row are there too. Reason: the audit chain
     lives in `SECURITY_DB`. A class stored in the registry and a row stored
     in the orchestrator would be two writes in two services, and one could
     happen without the other. Derived from the row, the class cannot change
     without it.*
   - *scenario-service gained no role check. It gained an identity: every
     registry environment has a store-managed `registry_uid`. A caller
     cannot set it, and `registry_uid` and `classification` are dropped from
     any document that is saved or seeded. The class is bound to the uid, so
     an environment that was deleted and made again under the same name is
     unclassified.*
   - *A bundled file and an inline environment have no uid and cannot be
     classified.*
   - *With the module on, `GET /environments` of the orchestrator adds
     `classification` to registry environments. The Environments page shows
     it in the list and has a "Security class" block for an admin.*
6. [x] Guard calls at every socket-opening site, and the source-walking
   test.
   *`worker/tests/test_security_guard_coverage.py` walks the worker and
   `payprobe_common` sources: a dial without a guard, an unknown listener or
   a stale exemption fails it. A scoped registry builds only the `tcp` and
   `http` adapters; the other adapter families refuse inside a security
   run.*
7. [x] Scope carried on the run to in-process execution, load workers and
   flow hosts.
   **Built as a refusal on 2026-12-26, not as written. Confirmed by the
   owner on 2026-12-27: the refusal stays until phase 4 carries the scope
   to the fleet.**
   *Changed while implementing: in-process only. A load worker refuses a
   shard that carries a scope and a flow host refuses a placement that
   carries one. No check of phase 2 or 3 needs the fleet, and a refusal is
   the safe state until phase 4 (volume) carries the scope there. Until
   then `PAYPROBE_SCOPE_KEY` has no use: the orchestrator signs and verifies
   with a key it makes at start. The setting is read, and it is not in the
   compose files or `.env.example` yet.*
8. [x] `scope_required` in the worker, plus the 400 on each entry point:
   runs, load runs, playground, saved simulators, networks, schedules,
   workflow `run` nodes.
   *Found while implementing:*
   - *An attack option is a named key of a step's configuration. The list is
     `security_scope.ATTACK_OPTIONS`, today one entry:
     `tamper_after_mac` (technique `mac_tamper`). Without a scope the step
     fails with `scope_required`. With one it fails with `not_implemented`
     until phase 2 builds it.*
   - *The 400 is on: runs, load runs, schedules with inline content, the
     execute-node route, saved simulators, flow launch, flow debug runs,
     networks and the Playground. A workflow `run` node starts through
     `POST /runs` or the load route with content named by id, so the same
     400 answers it. No agent-hub test was added for that.*
9. [x] Test: a fresh start has no record, no test card range, no finding
   and no classified environment, with the example seed directories mounted.
   Then the refusal tests: no record, expired record, revoked record, wrong
   host, wrong port, DNS change after approval, redirect, production,
   unclassified, a seeded environment that claims `test`, `external`,
   provider host, wrong role, service token, same person as approver, a
   non-loopback target with dev claims, with a dev `PAYPROBE_ENV` and with
   the placeholder secret, card
   number outside the ranges, disallowed step kind, limits exceeded,
   start after stop-all.
   *In `orchestrator/tests/test_security_api.py`, `test_security_store.py`,
   `worker/tests/test_security_scope.py`, `test_security_run_worker.py` and
   `scenario-service/tests/test_environment_identity.py`. One test sends a
   card number, a PIN block, a CVV, track data, a PIN and a key, then reads
   the log at DEBUG, the run record, the stream, `GET /runs/{id}` and the
   module's three tables, and finds none of them, as typed or as hex. Three
   more were added after a review: with the setting off an ordinary run and
   its cancel never open the security store; an environment name that looks
   like card data is refused; `auth-service/tests/test_auth.py` proves a
   user can hold the `security` role and that the token's `sub` is the user
   name, which the two-person rule compares.*
10. [x] Test: no tool that starts, approves or accepts exists in
    `agent_toolkit.REGISTRY` or the MCP registry.
    *`mcp-server/tests/test_no_security_tools.py`. It checks names and the
    routes the tool layers call. The older tool `stop_all_load_workers`
    stays: it is not about security runs.*
11. [x] `GET /modules` in the orchestrator. Portal: `module` on `NavItem`
    (`core/nav.model.ts`), the filter in `layout/sidenav.component.ts`, the
    matcher and guard in `app.routes.ts`, the folder `security/` with the
    Overview, Authorisations and Audit tabs and their in-app guide (S7).
    Test: with the setting off, `GET /modules` says false and `/security/*`
    answers 404. Host `npm run build` and a click-through.
    *Built on the host: `npm run format:check` clean, `npm run build`
    passes, no warning from the new files. Clicked through with a headless
    Chrome against scenario-service and the orchestrator started from
    source in dev mode: classify an environment, create and approve a
    record for 127.0.0.1, see a record for another host refused, stop all,
    resume, verify the chain. Not exercised in a browser: two real users
    with real roles (the two-person rule is covered by the API tests), and
    the path through nginx (`/api/orch/` forwards every orchestrator route,
    read in the four nginx files, not run). The Playwright suite under
    `portal/e2e` was not run: its package is not installed here. The
    page has no "start a run" control: the Runs tab is phase 2, and a run of
    this phase starts with `POST /security/runs`.*
    *Found on the owner's first use, 2026-12-27. With the setting off
    nothing in the portal said the module exists: Settings, System now has
    a read-only "Optional modules" row with the state and the setting to
    change. The Authorisations page did not say what to do first: a
    "Next" strip (`security-path.component.ts`, logic in `pathSteps` of
    `security.model.ts`) shows the four steps to a run with the one that
    is this person's to do; the record form
    (`security-record-form.component.ts`) offers the hosts of the
    environment's tcp and http connections as picks and suggests the
    environment, the name and the owner; each record has a line that says
    what it waits for, "Copy as new" and, for an approved record, the API
    call that starts a run. The page reads and suggests; it saves nothing
    by itself and no rule moved to it. Same headless click-through, in dev
    mode with dev claims; the texts of a trusted installation were looked
    at with the state answer patched in the browser, not on a stack with
    real sign-in. `security.model.spec.ts` holds 13 cases for the steps,
    the line under a record and the offered hosts; the portal has no test
    runner installed, so they were run once with a small shim (13 passed),
    not by CI. Known gap: the strip says "ready" for an environment whose
    `mode` is `mock`, and the run is then refused ("runs in mock mode");
    the overview does not carry the mode. A "Start a run" form on the
    page was offered and the owner decided on 2026-12-27 to leave it for
    phase 2, with the Runs and Findings pages: until then the path ends at
    the API call the page shows.*
12. [x] Docs in the same PR: `CLAUDE.md` (a new invariant), ATLAS section 7,
    `SECURITY.md`, the configuration reference, `deploy/.env.example` and
    `infra/docker/.env.example` (there is none at the repository root), the
    four compose files (`SECURITY_DB`), the `payprobe-config-and-flags`
    skill.
    *`orchestrator/tests/test_compose_persistence.py` now requires
    `SECURITY_DB` on the data volume in every compose file.*

*Decided by the owner on 2026-12-27, with the merge of phase 1 (PR #29):*
- *The redactor marker `[removed:<kind>]` stays global. It is not behind
  `PAYPROBE_SECURITY_MODULE`.*
- *Ordinary runs keep the frame as hex in the wire journal, as before. Only
  a security run keeps no frame bytes. `SECURITY.md` says so.*
- *Whether a service token may certify a run (left open in phase 0) is
  decided in phase 2, with the security gate.*
- *A "Start a run" form on the page comes in phase 2 with the Runs tab.*

### Phase 2: first useful release

1. [x] Checks 1, 5, 6, 9, each with its safe and unsafe mode. *Built
   2026-12-27. The attack transforms are gated once in
   `payprobe_common/security_scope.py` (`BUILT_TECHNIQUES`, `active_attacks`,
   `applying`/`current_attacks`): `mac_tamper` via `pack_with_mac(tamper=True)`,
   `webhook_forgery` via the http runner's signature corruption, `cross_tenant`
   as a gated cross-tenant request, `data_leak` passive via `redact.sensitive_paths`
   + the `not_contains` operator. Each has a safe-passes / unsafe-fails test in
   `worker/tests/test_security_run_worker.py`. Recipes under
   `examples/security/` (not seeded).*
2. [x] Findings store, status moves, retest, risk acceptance; the fix text per
   check and case. *`orchestrator/api/security/store.py` (the `security_findings`
   table, append-only audit of opens/reopens/fixes/accepts), `checks.py` (the
   catalog + `derive_findings`). `run_ended` derives findings from the summary.*
3. [x] `security` gate in `report_service/gates.py`; `verify_content_hash`.
   *`security_gate` + `finding_content_hash`/`verify_content_hash`; folded into
   certify by `_fold_security_gate` in the orchestrator.*
4. [~] The Runs and Findings tabs of the Security group, with their in-app
   guide. The Overview gets findings and the gate state. Host
   `npm run build` and a click-through. *Built 2026-12-27: the Runs tab (a
   Start form over approved records and saved scenarios, plus recent runs with
   Stop/Open) and the Findings tab (the Go/No-Go banner, worst-first findings
   with an expandable detail and an inline risk-acceptance) are in
   `packages/portal/src/app/security/`; the Overview carries a Findings column.
   Host `npm run build` (production, AOT) verified clean. The click-through with
   a running stack and two real users is owed, as on every portal ADR.*
5. [x] Test: no card number, PIN block, CVV or key reaches a finding, a log
   line or a report. *The verdict detail names field paths only; the store
   redacts title and detail again; covered in `test_security_checks.py` and the
   end-to-end run test asserts no PAN in the output.*
6. [x] PCI DSS mappings checked against the text, or removed. *Each built check
   in `checks.py` carries the requirements it speaks to (6.2.4, 3.3.1, 7.2.1, …).*
7. [ ] Website repository: status in `readiness-model.ts` and `platform.ts`.

### Phase 3: protocol depth

1. [ ] Checks 2, 3, 4, 7; ATC history in the VISA simulator; a key store in
   the provider simulators.

### Phase 4: volume and transport

1. [ ] Checks 8 and 10; the timeline of declines and 429 answers.

### Phase 5: agents

1. [ ] Decide from the findings of phases 2 to 4 whether to build it.
