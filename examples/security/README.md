# Security check examples (ADR-0021)

Recipes for the four checks built in phase 2. **Nothing here is seeded** — no
seeder reads `examples/`. A fresh installation stays empty; you import or adapt
these yourself.

Each check is a scenario your security run executes against *your own test
application*, under an approved authorisation record whose technique list names
the check. The run proves whether a control holds:

- **safe** — the control held (the application rejected the attack, or did not
  leak). The scenario's assertions pass.
- **unsafe** — the control did not hold. A finding opens; a later run that comes
  back safe resolves it (a retest).

Every number here is a **test card** (`400000…` test BIN) and every key is
**test material** (RFC vectors). Never put a real PAN, PIN, CVV or key in one of
these files — the one redactor removes them from any finding, log or report, but
the rule is not to have them.

The fences still apply (ADR-0021): the module is off by default
(`PAYPROBE_SECURITY_MODULE=1`), the environment must be classified `test`, the
record needs two-person approval, and the signed scope is checked where every
socket opens. See [`SECURITY.md`](../../SECURITY.md).

## The four checks

| Folder | Check | What it sends | Safe application |
|---|---|---|---|
| `mac_tamper/` | MAC not verified | an ISO 8583 message with a wrong MAC | verifies the MAC on DE 128 and declines |
| `webhook_forgery/` | Unsigned webhook accepted | a webhook with a corrupted signature | verifies the signature and rejects |
| `cross_tenant/` | Tenant isolation broken | one tenant's token against another's resource | refuses with 403 |
| `data_leak/` | Sensitive data in a response | a normal request with a test PAN | masks the PAN in its reply |

## Running one

1. Register a connection to your test application (the wizard, ADR-0017).
2. Classify its environment `test` (Security → Authorisations needs an `admin`).
3. Create an authorisation record naming the exact target(s) and the technique;
   a second person with the `security` role approves it.
4. Import the check scenario (adjust the target name and URL to your connection).
5. Security → Runs → Start, pick the record and the scenario.
6. Read the verdict on Security → Findings.

`mac_tamper/` ships two ISO 8583 responder configs so you can see both verdicts
without a real application: `simulator-verifies.json` (safe) and
`simulator-ignores.json` (unsafe). The other three point at your own test
receiver, because the application under test is yours.
