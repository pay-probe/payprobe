# ADR-0019: Secrets at rest are required outside dev, and old plaintext is encrypted on start

**Status:** Accepted (2026-12-12, on David's pick of option 3 for assessment item 2); phases 1 to 3 built the same day
**Date:** 2026-12-12
**Deciders:** David (platform owner)

## Context

`payprobe_common/crypto.py` `SecretBox` encrypts secret-named fields at rest
(`enc:v1:` + Fernet) when `PAYPROBE_SECRET_KEY` is set, and is a passthrough
when it is not. State on 2026-12-12, before this ADR:

1. **The key did not reach the services that store secrets.** The full
   compose files (`deploy/`, `infra/docker/docker-compose.yml`, `.hub.yml`)
   passed it to agent-hub only. scenario-service (connections, variables,
   test keys, NATS servers, assistant config) and the orchestrator (saved
   simulators, sign-offs) ran without it. Fixed on 2026-12-12 in the same
   branch (all four compose files now pass it to the three services).
2. **Nothing requires the key.** A deployment with `PAYPROBE_ENV=prod` and no
   key starts and writes every secret as plaintext JSON. The auth gate on the
   same services already fails closed outside `dev | development | test |
   local`; the key does not.
3. **Setting the key later leaves old secrets in plaintext.** Each store
   encrypts on its next write only. Only `assist_store.py` re-saves legacy
   plaintext on load (lines 66 to 70). A connection saved before the key
   stays plaintext until someone edits it.
4. **Secret variables are never encrypted.** `variable_store.py` does not use
   SecretBox at all, while `GET /secrets` marks every secret variable
   `"encrypted": true` whenever a key is set. The Secrets page states
   something false.
5. **Key loss is silent in one direction.** Measured 2026-12-12 in a scratch
   directory: a different key raises `InvalidToken` when the orchestrator loads
   `simulators.json`; no key leaves `enc:v1:...` in memory, so the service uses
   the ciphertext as the password.

## Decision

1. **Outside dev the key is required.** At startup scenario-service, the
   orchestrator and agent-hub call `payprobe_common.crypto.require_secret_key(service)`.
   When `PAYPROBE_ENV` is not one of `dev`, `development`, `test`, `local`
   (unset counts as not dev, as for the auth gate) and the key is unset, it
   raises `RuntimeError("<service>: PAYPROBE_SECRET_KEY is required when
   PAYPROBE_ENV=<value> ...")` and the service does not start. No new setting:
   `PAYPROBE_ENV=dev` is the only way to run without a key.
2. **Each file-backed store encrypts old plaintext once, on load.** When the
   key is set and the file on disk holds a secret value that is not
   `enc:v1:`, the store writes itself back immediately (the
   `assist_store.py` precedent) and logs one INFO line with the store name.
   Detection is `SecretBox.needs_encryption(doc)`: true when
   `encrypt_doc(doc) != doc`. Stores: connections, NATS servers, environments,
   test-data keys, assistant config (already did), variables (scenario-service);
   saved simulators, sign-offs (orchestrator). Sign-offs keep a valid
   `content_hash`: it is computed over the decrypted evidence.
3. **Secret variables are encrypted at rest.** `VariableStore` encrypts the
   value of every name in `secret_names` for its scope on save, and decrypts
   tagged values on load. A secret variable is read back as a string.
4. **Cost.** Startup only: one `encrypt_doc` pass per store file to detect
   plaintext, one write when found. Nothing on a request path changes.

## Options considered

### Option 1: leave the key optional (status quo after the compose fix)

- Pro: an empty `.env` starts anywhere.
- Con: a production deployment can still run with plaintext secrets, and
  nothing says so except the Secrets page banner.

### Option 2: require the key outside dev

- Pro: fail closed, like the auth gate.
- Con: secrets written before the key stay plaintext until edited.

### Option 3: option 2 plus re-encrypt on start (chosen)

- Pro: setting the key on an existing deployment encrypts what is already on
  disk at the next start.
- Con: six stores gain a load-time check; a first start with a new key
  rewrites their files.

### Option 4: an escape-hatch flag (`PAYPROBE_ALLOW_PLAINTEXT_SECRETS`)

- Con: one more setting that exists to undo a safety rule; `PAYPROBE_ENV=dev`
  already is that switch. Rejected on lean configuration.

## Consequences

**Easier:** turning encryption on is "set the key, restart". The Secrets page
banner and the vault entries tell the truth for variables.

**Harder:**
- An upgrade of a deployment with `PAYPROBE_ENV=prod` and no key stops at
  start until the key is set. The error names the variable and the command
  in `deploy/.env.example`.
- The key must be backed up with the data volumes. A lost key makes every
  `enc:v1:` value unreadable; there is no recovery.
- A store file is rewritten on the first start with a key. A backup taken
  before that start still holds the plaintext.

**Revisit:** key rotation (decrypt with the old key, encrypt with the new
one) is not built; today it means re-entering every secret.

**Out of scope here:**
- agent-hub heartbeat and workflow journals written before the key: they
  live in PostgreSQL and need a batched backfill. agent-hub still refuses to
  start without a key outside dev (Decision 1), so new journals are
  encrypted.
- Key rotation.
- Detecting a removed key (`enc:v1:` values present, no key) at startup;
  under Decision 1 that only happens in dev.

## Action items

### Phase 1: compose (done 2026-12-12)

1. [x] All four compose files pass `PAYPROBE_SECRET_KEY` to scenario-service,
   orchestrator and agent-hub; `.env.example` files, `deploy/README.md`,
   `SECURITY.md`, the offline-minimal guide and the config skill name it.

### Phase 2: require and re-encrypt

2. [x] `payprobe_common/crypto.py`: `DEV_ENVS`, `require_secret_key(service)`,
   `SecretBox.needs_encryption(doc)`. Tests in
   `scenario-service/tests/test_secrets.py`.
3. [x] Startup calls in `scenario-service/api/main.py` (lifespan),
   `orchestrator/api/main.py` (startup), `agent-hub/agent_hub/main.py`
   (lifespan). Test: scenario-service refuses to start with
   `PAYPROBE_ENV=prod` and no key.
   *Found while implementing: the orchestrator got the same test. The
   agent-hub call is not covered by a test that runs here: its suite skips
   without a reachable PostgreSQL.*
4. [x] Re-encrypt on load in the eight stores; one test per store kind that
   writes a plaintext file, loads it with a key and finds `enc:v1:` on disk.
   *Found while implementing: the check, save and log step is one shared
   helper, `payprobe_common.crypto.reencrypt_on_load`, so the stores do not
   each grow a copy. Test-data keys and variables pass it their values under
   a secret-named key, since their field names (`value`, the variable name)
   are not secret-named.*
5. [x] `VariableStore` encrypts secret variables; test.

### Phase 3: docs

6. [x] `.env.example` files, `deploy/README.md`, `SECURITY.md`, config skill,
   offline-minimal guide, `CLAUDE.md` ADR list, `docs/ATLAS.md`.
