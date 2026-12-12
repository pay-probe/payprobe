# ADR-0018: Captured traffic becomes a runnable regression baseline

**Status:** Accepted (2026-12-12, on David's pick of item 41 from the 2026-12-12 feature list); phases 0 to 6 built the same day; host click-through of the capture panel owed
**Date:** 2026-12-12
**Deciders:** David (platform owner)

## Context

Item 41 asked for "traffic to scenario": record real traffic, mask card data,
save it as a scenario with an expected result, replay it against a new build
and see what changed. Most of the pipe exists; the scenario it produces does
not run and does not compare anything.

What exists, read from the code on 2026-12-12:

| Piece | Where | What it does |
|---|---|---|
| Proxy capture | `worker/adapters/tcp/capture.py` `CaptureBuffer` | Bounded ring (default 5,000 frames) of decoded, redacted frames from a `tap` / `intercept` / `stub` proxy (ADR-0002) |
| Capture to scenario | `capture.py` `build_scenario_draft`, `POST /simulators/{sid}/capture/save-as-scenario`, MCP `save_proxy_capture_as_scenario`, portal Simulators capture panel | One `send_message` step per request/response pair, payload = captured MTI + DE values, one assertion `response_code eq <DE 39>` |
| Playground to scenario | `orchestrator/api/playground.py` `build_playground_scenario`, `POST /playground/save-as-scenario` (ADR-0007) | Same idea for Playground history; a second copy of the step builder |
| Assertions | `worker/adapters/base/base_adapter.py` `assert_response` | Dotted paths (`fields.39`), `eq` and friends, `${request.values.N}` echo checks resolved by the runner; each result keeps expected and actual |
| Regression vs last GO | `report_service/gates.py` `regressions()` | A step that passed in the baseline run and fails now is a regression; the gates use it |
| Generators | `worker/engine/generators.py` | `${card.pan}` / `.expiry` / `.track2` from the scenario's `card_pool`, `${seq.stan(6)}`, `${now.rrn}`, `${now.fmt(...)}` |

Chronoscope (portal `topologies/chronoscope/`) replays polled network-graph
frames on a time scrubber. It holds no messages and is not a replay source.

Defects found on the way, each fixed by an action item below:

1. **The saved scenario cannot run.** The payload carries the masked values
   (`411111******1111` in DE 2, `*********` in DE 35, `******` in DE 52). A
   host declines them, and the captured STAN (DE 11) and RRN (DE 37) are sent
   again verbatim, so a second run is a duplicate.
2. **The only expectation is DE 39.** A build that changes the authorization
   code length, drops DE 54 or echoes the wrong STAN still passes.
3. **Pairing is "the next response after a request".** The capture holds every
   connection of the proxy in one buffer, and rows carry no connection id. Two
   terminals talking at once, or a host that answers out of order, pair the
   wrong response with a request. An unanswered request silently disappears.
4. **Masking misses card data.** `_FULL_MASK_DE` is `{14, 35, 45, 52, 53}`.
   DE 34 (extended PAN), DE 36 (track 3) and the card tags inside DE 55
   (`5A` PAN, `57` track 2 equivalent, `5F24` expiry, `5F20` cardholder name)
   are stored in the clear.
5. **A draft can be built from unredacted rows.** `capture.redact: false` is a
   proxy setting; `build_scenario_draft` copies whatever the rows hold, so that
   setting puts clear PANs into a stored scenario.

## Decision

1. **One replay module.** `worker/adapters/tcp/replay.py` owns pairing, request
   tokenization and baseline assertions. The proxy capture
   (`build_scenario_draft`) and the Playground (`build_playground_scenario`)
   build ISO 8583 steps through it. Masking stays in `capture.py`
   (`mask_pan`, `redact_values`).
2. **Masking is tightened and applied again at build time.**
   - `_FULL_MASK_DE` becomes `{14, 34, 35, 36, 45, 52, 53}`.
   - DE 55 is parsed as BER-TLV and the tags `5A`, `56`, `57`, `5F20`, `5F24`,
     `9F1F`, `9F20`, `9F6B` are removed. A DE 55 that does not parse is masked
     whole.
   - Every builder calls `redact_values` on the rows it reads, whatever the
     proxy's `redact` setting. Masking is idempotent, so redacted rows do not
     change. The raw hex (`store_raw`) is never read by a builder.
3. **Pairing by correlation, per connection.** Each capture row carries
   `conn`, a serial per accepted client connection. A response pairs with the
   oldest open request on the same connection that has the same DE 11 (and the
   same DE 41 when both carry it) and whose MTI is the request's response
   class (third digit + 1: `0100`→`0110`, `0420`→`0430`, `0800`→`0810`). A
   pair without DE 11 falls back to first-in-first-out on that connection.
   Requests left without a response are counted as `unanswered` and do not
   become steps. Only request-class client messages queue and only
   response-class host messages match: a request the host sends (an `0800`)
   and the client's answer are counted as `host_initiated` and not replayed.
4. **Request tokenization (default on; `tokenize: false` keeps the captured
   values).**

   | DE | Becomes |
   |---|---|
   | 2 | `${card.pan}` |
   | 14 | `${card.expiry}` |
   | 35 | `${card.track2}` |
   | 7 | `${now.fmt(%m%d%H%M%S)}` |
   | 11 | `${seq.stan(6)}` |
   | 12 | `${now.fmt(%H%M%S)}` (6 digits) or `${now.fmt(%y%m%d%H%M%S)}` (12 digits) |
   | 13 | `${now.fmt(%m%d)}` |
   | 37 | `${now.rrn}` |
   | 34, 36, 45, 52, 53 | dropped: masked, or PIN material that cannot be replayed |
   | 64, 128 | dropped: the connection's MAC spec computes the MAC (ADR-0013) |
   | 55 | kept as redacted; a warning says the cryptogram `9F26` is the captured one |

   The `${card.*}` tokens need a card pool. The save request takes
   `card_pool` (a name from the test-data registry) and sets it on the
   scenario. Without one the save still succeeds, and the response warns that
   the run fails with `card.*: card pool is empty` until a pool is set.
5. **The baseline is generated assertions (default on; `baseline: false`
   keeps only `response_code eq`).** For each pair:
   - `mti eq <recorded MTI>`;
   - `de_list eq [<recorded field numbers>]`, which catches an added or
     removed field;
   - for each recorded response DE, in this order: if its recorded value equals
     the recorded request's value of the same DE, an echo check
     `fields.<de> eq ${request.values.<de>}`; else if the DE is in the ignore
     set, nothing; else if the value is masked (contains `*`), nothing (its
     presence is in `de_list`); else `fields.<de> eq <recorded value>`.
   - The default ignore set is `{7, 12, 13, 15, 37, 38, 54, 55, 64, 128}`:
     times, settlement date, host-made RRN and authorization code, balances,
     issuer EMV data and MACs. `ignore_fields` in the save request replaces it.
   - Cost: at most 2 + 128 `eq` checks per step, run by the existing
     `assert_response`, also in load runs. Measured 2026-12-12 on the Mac
     (arm64, Python 3.13), 30-field response, 31 assertions: 31 µs to evaluate
     plus 73 µs to resolve the `${request.values.N}` echoes, about 104 µs per
     step. At 500 TPS that is about 5% of one core. A load copy of a replay
     scenario can be saved with `baseline: false`.
6. **Run-to-run comparison uses what exists.** Running the saved scenario
   against a new build fails each changed field as an assertion with expected
   and actual. `regressions()` against the last GO run and the gates work
   unchanged. No new store, no diff engine, no second pass/fail mechanism.
7. **The save reports what it did.** Both save endpoints return
   `{scenario_id, name, steps, unanswered, unmatched_responses, undecoded,
   host_initiated, tokenized: [de], dropped: [de], warnings: [text]}`. The scenario description lists the same
   facts, so a reader of the scenario knows it came from traffic.
8. **API and MCP.** `SaveCaptureRequest` and `PlaygroundSaveRequest` gain
   `card_pool: str | None`, `tokenize: bool = True`, `baseline: bool = True`,
   `ignore_fields: list[str] | None`. The MCP tool
   `save_proxy_capture_as_scenario` gains the same parameters; the portal
   catalog is regenerated.
9. **Portal.** The Playground save box gains a card-pool picker and names
   the warning count. The Simulators capture panel's save row gains a card-pool
   picker, "Keep captured values" (tokenize off), "Compare every response
   field" (baseline) and an ignore-fields input. After a save it shows the
   report from point 7. The in-app guide entry for the capture panel says what
   a replay scenario checks and what it cannot replay.

## Options considered

### Baseline

#### Option A: generated assertions on the scenario (chosen)

- Pro: the runner, the run detail view, `regressions()` and the gates already
  understand assertions. Nothing new to store or render.
- Pro: the author can edit or delete one expectation in the existing editor.
- Con: a 30-field response becomes about 25 assertions on the step; the step
  editor's assertion list gets long.

#### Option B: a recorded-response block on the step plus a diff engine

- Pro: one compact `baseline: {response, ignore}` block; a dedicated diff view.
- Con: a new model field, a new runner path, a new portal view, and a second
  pass/fail mechanism beside assertions that gates and `regressions()` must be
  taught. Lost on cost and on "one thing, one home".

#### Option C: diff two runs' stored responses, no expected values

- Pro: no authoring at all.
- Con: no verdict for a single run; needs both runs' full responses kept;
  every volatile field is noise. Lost because it cannot answer "did this
  build pass?".

#### Option D: do nothing

- Con: the saved scenario does not run (defect 1) and checks only DE 39
  (defect 2). Rejected.

### Card data in the replayed request

#### Option T1: generator tokens bound to a card pool (chosen)

- Pro: DE 2, 14 and 35 describe the same card in one transaction; the pool is
  the test-data registry David already maintains.
- Con: a replay needs a pool before it runs.

#### Option T2: keep the masked literals and let the author edit them

- Con: the scenario fails on its first run, every time. This is today's
  behaviour.

#### Option T3: `${rand.pan(<BIN>)}` from the masked PAN's first six digits

- Pro: runs without a pool and keeps the BIN, so routing is the same.
- Con: each token draws a new number, so DE 2 and DE 35 disagree, and a random
  Luhn-valid PAN is not a card the test host knows. Lost on consistency.

## Trade-off analysis

| | A (chosen) | B | C | D |
|---|---|---|---|---|
| Verdict for one run | yes | yes | no | DE 39 only |
| New stored shape | none | step field | full responses per run | none |
| Works with gates and `regressions()` | unchanged | needs changes | needs changes | unchanged |
| Author can edit one expectation | yes, existing editor | new UI | no | yes |
| Portal work | save options + report | new diff view | new diff view | none |

## Consequences

**Easier:** a capture from a real terminal-to-host link becomes a scenario
that runs on the next build and names every field that changed. The same holds
for Playground sessions.

**Harder:**
- Reviewers hold one more rule: a scenario builder reads only redacted rows.
- **One card per run.** The runner binds one pool card per scenario run, so
  every step of a replay sends the same card. A capture with several cards
  replays all of them with one card from the pool; answers that depend on the
  card (BIN routing, limits, a blocked card) fail as false regressions. The
  save warns when the capture holds more than one card. Per-step cards are
  the option if this bites.
- **What the masking covers.** DE 2 (BIN + last 4), DE 14, 34, 35, 36, 45,
  52, 53 (whole) and the DE 55 card tags. Private-use fields (DE 48, 61 to
  63, 120 to 127) are not masked and can carry CVV2 or account data in some
  dialects; a recorded response value outside the ignore set is copied into
  an assertion as it was. A dialect that puts card data there needs those
  DEs masked first (a later change to `_FULL_MASK_DE` or a per-format mask
  list).
- The ignore set is a guess about which fields are volatile. A host with
  another volatile field fails until the author adds it to `ignore_fields` or
  deletes the assertion.
- `${seq.stan(6)}` starts at `000001` in each functional run. A host that
  rejects a STAN reused within a day sees duplicates on the second run that
  day. That is the generators' existing behaviour, written down here.
- `${now.fmt(...)}` is UTC. A host that checks DE 7 / 12 / 13 against its
  local clock needs the offset form `${now.fmt(%m%d%H%M%S,4)}`, edited by
  hand.

**Revisit:** when a second capture source exists (participant traces, a log
import), pairing and tokenization move from `tcp/replay.py` to a protocol-
neutral home.

**Out of scope here:**
- Participant traces (Network Trace) as a source: they are stored unmasked
  today (assessment item 4); that fix comes first.
- Importing a log or pcap file: the file format is David's call, and reading
  a pcap needs TCP stream reassembly.
- HTTP, Kafka and NATS capture: the proxy is TCP only.
- Regenerating a PIN block or an ARQC on replay: needs the keys by reference
  and the EMV crypto path; a later ADR.
- A side-by-side diff view: the assertion table already shows expected and
  actual.

## Action items

### Phase 0: decision

1. [x] This ADR; ADR-0002 status line points here; ADR count and list in
   `CLAUDE.md` and `docs/ATLAS.md`.

### Phase 1: masking

2. [x] `capture.py`: `_FULL_MASK_DE` adds 34 and 36; DE 55 tag-level
   redaction through `payprobe_common/iso8583/tlv.py`; a DE 55 that does not
   parse is masked whole. Tests in `worker/tests/test_capture.py`.
3. [x] Builders re-apply `redact_values`; a test with a `redact: false`
   capture proves no clear PAN reaches the draft.

### Phase 2: pairing

4. [x] `proxy.py` passes a per-connection serial into `CaptureBuffer.add`;
   rows carry `conn` (the stub path too).
5. [x] `replay.pair_exchanges(rows)`: correlation by connection, DE 11, DE 41
   and response class, FIFO fallback, `unanswered` count. Tests: interleaved
   connections, out-of-order answers, unanswered request.

### Phase 3: tokenization and baseline

6. [x] `replay.tokenize_request(mti, values)` per Decision 4, returning the
   tokenized values plus `tokenized` / `dropped` / `warnings`.
7. [x] `replay.baseline_assertions(request, response, ignore)` per
   Decision 5.
8. [x] `build_scenario_draft` and `build_playground_scenario` use both; the
   draft sets `card_pool` and lists the facts in its description.
   *Found while implementing: a Playground response without its field map
   (`fields`) still keeps its `response_code eq` assertion, as before.*
9. [x] End-to-end test: a proxy in front of a `TcpResponder`, traffic through
   it, the draft run by `WorkerEngine` against the responder passes; a changed
   responder rule fails exactly the changed field.
10. [x] Measure the assertion cost per step (a 30-field response) and write
    the number into Decision 5.

### Phase 4: API and MCP

11. [x] `SaveCaptureRequest` and `PlaygroundSaveRequest` gain the four options;
    both endpoints return the report of Decision 7. Orchestrator tests.
12. [x] MCP `save_proxy_capture_as_scenario` gains the options;
    `gen_catalog.py` run.
    *Found while implementing: `save_playground_as_scenario` got the same
    options; both send only the values that differ from the server default.
    The catalog lists names only, so it did not change.*

### Phase 5: portal

13. [x] Simulators capture panel: card-pool picker, the two toggles, ignore
    fields, the result report; in-app guide entry. Playground save box:
    card-pool picker and warning count. `ng build` on the host.
    *Built 2026-12-12; `ng build` exit 0 on the Mac. Click-through against a
    running proxy is still owed.*

### Phase 6: docs

14. [x] ADR-0002 and ADR-0007 status lines, `docs/ATLAS.md`, the
    `payprobe-run-and-operate` skill's capture section, this ADR's status.
