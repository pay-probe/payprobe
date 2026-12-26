"""Encryption-at-rest for stored secrets (shared across services).

File-backed registries hold credentials — switch sign-on keys, HSM secrets, API
keys, TLS material — and sign-off snapshots may carry secret-named fields too.
Those were persisted as plaintext JSON. This module encrypts secret-named fields
**at rest** while keeping plaintext in memory for runtime use, so a leaked
file/backup/volume doesn't leak credentials.

Lives in the shared :mod:`payprobe_common` package so the scenario-service
(connections / variables / keys) and the orchestrator (sign-off snapshots) share
one ``SecretBox`` and one ciphertext format.

Design:

* **Opt-in, fail-open to plaintext.** Set ``PAYPROBE_SECRET_KEY`` (a Fernet key)
  to enable. With no key the box is a no-op — same behaviour as before — so dev
  and existing deployments keep working, then encrypt on the next write once a
  key is set. Generate one with ``SecretBox.generate_key()``.
* **Field-targeted.** Only values under secret-looking keys (``password``,
  ``api_key``, ``*_secret``, ``private_key``, …) are encrypted; non-secret config
  (host, port, framing) stays readable in the file.
* **Self-describing ciphertext.** Encrypted values are tagged ``enc:v1:<token>``
  so decryption is keyed off the value, not the field name — a renamed field
  still decrypts, and already-encrypted values are never double-wrapped.

If ``PAYPROBE_SECRET_KEY`` is set but the ``cryptography`` package is missing, we
raise rather than silently store plaintext — a configured intent to encrypt must
not fail open.
"""
from __future__ import annotations

import os
from typing import Any

_PREFIX = "enc:v1:"

# Keys whose values are treated as secret (case-insensitive, exact or suffix).
_SECRET_EXACT = {
    "password", "passwd", "secret", "secret_key", "secretkey", "api_key",
    "apikey", "token", "passphrase", "private_key", "credential", "credentials",
    "client_secret", "auth_token", "pin", "pin_key", "kek", "zmk", "tmk",
    # NATS auth (ADR-0006): the nkey seed and JWT creds are bearer secrets.
    "nkey_seed", "creds", "user_jwt",
    # Payment cryptography keys a simulator or connection may carry (ADR-0013):
    # MAC keys, card-verification / PIN-verification keys, EMV master keys, DUKPT BDK.
    "mak", "mac_key", "cvk", "pvk", "mdk", "imk", "bdk", "zpk", "session_key",
    # Database probe connections (ADR-0012): a DSN commonly embeds a password.
    "dsn",
}
_SECRET_SUFFIXES = ("_password", "_secret", "_token", "_api_key", "_apikey",
                    "_passphrase", "_private_key", "_credential")
# Explicitly NOT secret even though they contain "key".
_SECRET_DENY = {"public_key", "key", "keys", "key_id", "kid", "primary_key"}


def fingerprint(value: str) -> str:
    """A short, non-reversible identifier for a secret value (sha256 prefix).

    Lets the UI show that a secret exists / changed without ever revealing it.
    """
    import hashlib

    if not value:
        return ""
    return hashlib.sha256(value.encode()).hexdigest()[:8]


#: Names that are secret only under a given parent key: ``mac.key`` is the MAC
#: key material (ADR-0013) although a bare ``key`` is too generic to treat as one.
_SECRET_IN_CONTEXT: dict[str, set[str]] = {"mac": {"key"}}


def is_secret_key(name: str, parent: str | None = None) -> bool:
    n = name.lower()
    if parent and n in _SECRET_IN_CONTEXT.get(parent.lower(), set()):
        return True
    if n in _SECRET_DENY:
        return False
    if n in _SECRET_EXACT:
        return True
    return any(n.endswith(suf) for suf in _SECRET_SUFFIXES)


class SecretBox:
    """Encrypt/decrypt secret values. Disabled (passthrough) when no key."""

    def __init__(self, key: str | None = None) -> None:
        self._key = key if key is not None else os.environ.get("PAYPROBE_SECRET_KEY")
        self._fernet = None
        if self._key:
            try:
                from cryptography.fernet import Fernet
            except ImportError as exc:  # configured to encrypt but can't → fail loud
                raise RuntimeError(
                    "PAYPROBE_SECRET_KEY is set but the 'cryptography' package is "
                    "not installed; cannot encrypt secrets at rest"
                ) from exc
            self._fernet = Fernet(self._key.encode() if isinstance(self._key, str) else self._key)

    @property
    def enabled(self) -> bool:
        return self._fernet is not None

    @staticmethod
    def generate_key() -> str:
        from cryptography.fernet import Fernet

        return Fernet.generate_key().decode()

    @staticmethod
    def is_encrypted(value: Any) -> bool:
        return isinstance(value, str) and value.startswith(_PREFIX)

    def encrypt(self, plaintext: str) -> str:
        if not self.enabled or self.is_encrypted(plaintext):
            return plaintext
        token = self._fernet.encrypt(plaintext.encode()).decode()  # type: ignore[union-attr]
        return _PREFIX + token

    def decrypt(self, value: str) -> str:
        if not self.is_encrypted(value):
            return value
        if not self.enabled:
            # value is encrypted but we have no key — can't recover; leave as-is
            return value
        token = value[len(_PREFIX):]
        return self._fernet.decrypt(token.encode()).decode()  # type: ignore[union-attr]

    # -- document helpers ----------------------------------------------------
    def encrypt_doc(self, doc: Any) -> Any:
        """Deep-copy ``doc`` encrypting values under secret-named keys."""
        if not self.enabled:
            return doc
        return self._walk(doc, encrypt=True)

    def decrypt_doc(self, doc: Any) -> Any:
        """Deep-copy ``doc`` decrypting any ``enc:v1:`` values (key-agnostic)."""
        return self._walk(doc, encrypt=False)

    def needs_encryption(self, doc: Any) -> bool:
        """True when the box has a key and ``doc`` (as read from disk) still
        holds a secret-named value in plaintext: a store then writes itself
        back once so the key covers what was stored before it (ADR-0019)."""
        return self.enabled and self.encrypt_doc(doc) != doc

    def _walk(
        self, node: Any, *, encrypt: bool, secret_ctx: bool = False, parent: str | None = None
    ) -> Any:
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            for k, v in node.items():
                out[k] = self._walk(
                    v, encrypt=encrypt, secret_ctx=is_secret_key(str(k), parent), parent=str(k)
                )
            return out
        if isinstance(node, list):
            return [
                self._walk(v, encrypt=encrypt, secret_ctx=secret_ctx, parent=parent) for v in node
            ]
        if isinstance(node, str):
            if encrypt:
                return self.encrypt(node) if secret_ctx else node
            return self.decrypt(node)  # decrypt is key-agnostic (tagged values)
        return node


#: Prefix of a masked secret as the APIs return it: the mask plus a fingerprint,
#: so a reader can see that a secret exists (and whether it changed) without
#: ever seeing it, and a writer can send the mask back unchanged to mean
#: "keep what is stored".
MASK_PREFIX = "••••"


def mask_value(value: str) -> str:
    """The API-visible form of a secret value (never reversible)."""
    return f"{MASK_PREFIX}{fingerprint(value)}" if value else ""


def is_masked(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(MASK_PREFIX)


def is_reference(value: Any) -> bool:
    """True for a value that is wholly one ``${...}`` reference, such as
    ``${secret.db_password}`` or ``${key.zpk}``. A reference names where a
    secret lives; it is not the secret, so the APIs show it as it is."""
    return (
        isinstance(value, str)
        and value.startswith("${")
        and value.endswith("}")
        and value.count("${") == 1
        and "}" not in value[:-1]
    )


#: The form the agent toolkit shows a model (``mask_secrets``): a second
#: spelling of the same thing, a fingerprint of a secret the reader never sees.
_AGENT_MASK_PREFIX, _AGENT_MASK_SUFFIX = "<secret:", ">"


def mask_fingerprint(value: Any) -> str | None:
    """The fingerprint a masked value carries, or None when ``value`` is not a
    mask. Knows both spellings: the API mask and the agent toolkit's."""
    if not isinstance(value, str):
        return None
    if value.startswith(MASK_PREFIX):
        return value[len(MASK_PREFIX):] or None
    if value.startswith(_AGENT_MASK_PREFIX) and value.endswith(_AGENT_MASK_SUFFIX):
        return value[len(_AGENT_MASK_PREFIX):-len(_AGENT_MASK_SUFFIX)] or None
    return None


def mask_doc(doc: Any, *, secret_ctx: bool = False, parent: str | None = None) -> Any:
    """Deep-copy ``doc`` replacing every string under a secret-named key (or
    inside a list under one) with :func:`mask_value`. Non-secret values and
    structure are untouched, so a masked document still describes its shape."""
    if isinstance(doc, dict):
        return {
            k: mask_doc(v, secret_ctx=is_secret_key(str(k), parent), parent=str(k))
            for k, v in doc.items()
        }
    if isinstance(doc, list):
        return [mask_doc(v, secret_ctx=secret_ctx, parent=parent) for v in doc]
    if isinstance(doc, str) and secret_ctx and doc:
        if is_masked(doc) or is_reference(doc):
            return doc
        return mask_value(doc)
    return doc


def merge_masked(incoming: Any, stored: Any) -> Any:
    """Apply an update that may carry masks: wherever ``incoming`` holds a masked
    value, the corresponding ``stored`` value is kept; everything else in
    ``incoming`` wins. Lets a client round-trip a masked document unchanged."""
    if isinstance(incoming, dict) and isinstance(stored, dict):
        return {k: merge_masked(v, stored.get(k)) for k, v in incoming.items()}
    if isinstance(incoming, list) and isinstance(stored, list):
        return [
            merge_masked(v, stored[i] if i < len(stored) else None) for i, v in enumerate(incoming)
        ]
    if is_masked(incoming) and isinstance(stored, str):
        return stored
    return incoming


def secret_index(*docs: Any) -> dict[str, set[str]]:
    """``{fingerprint: {values}}`` for every secret the given documents hold:
    each non-empty string under a secret-named key (or in a list under one),
    the same walk :func:`mask_doc` masks. References and masks are left out.
    More than one value under one fingerprint means the fingerprint is
    ambiguous (a collision); :func:`unmask_doc` then refuses to pick."""
    index: dict[str, set[str]] = {}

    def walk(node: Any, secret_ctx: bool, parent: str | None) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, is_secret_key(str(k), parent), str(k))
        elif isinstance(node, list):
            for v in node:
                walk(v, secret_ctx, parent)
        elif (
            isinstance(node, str)
            and secret_ctx
            and node
            and not is_masked(node)
            and not is_reference(node)
        ):
            index.setdefault(fingerprint(node), set()).add(node)

    for doc in docs:
        walk(doc, False, None)
    return index


def unmask_doc(incoming: Any, index: dict[str, set[str]]) -> tuple[Any, list[str]]:
    """Replace every mask in ``incoming`` by the stored secret it stands for.

    A mask is a reference, by fingerprint, to a secret the registry already
    holds: a client that read a masked document can send it back unchanged,
    moved, reordered or copied under another name, and each mask resolves to
    the value in ``index`` (see :func:`secret_index`) with that fingerprint.

    A mask resolves only where a read would mask the value again: under a
    secret-named key, or in a list under one (the walk of :func:`mask_doc`).
    Anywhere else it is refused. Without that rule a writer could put the
    mask of a stored secret into ``description``, save, and read the secret.

    Returns ``(document, unresolved)``. ``unresolved`` lists the dotted paths
    of masks that were not replaced: no stored secret behind them, more than
    one (an ambiguous fingerprint), or a field that is not secret. A caller
    must refuse the write when it is not empty: saving the document would
    store the mask itself as the value."""
    unresolved: list[str] = []

    def walk(node: Any, path: str, secret_ctx: bool, parent: str | None) -> Any:
        if isinstance(node, dict):
            return {
                k: walk(
                    v,
                    f"{path}.{k}" if path else str(k),
                    is_secret_key(str(k), parent),
                    str(k),
                )
                for k, v in node.items()
            }
        if isinstance(node, list):
            return [walk(v, f"{path}[{i}]", secret_ctx, parent) for i, v in enumerate(node)]
        fp = mask_fingerprint(node)
        if fp is None:
            return node
        values = (index.get(fp) or set()) if secret_ctx else set()
        if len(values) == 1:
            return next(iter(values))
        unresolved.append(path or "(value)")
        return node

    return walk(incoming, "", False, None), unresolved


def find_masks(doc: Any) -> list[str]:
    """Dotted paths of every masked value in ``doc`` (empty when there is
    none). Used to refuse a configuration that would send a mask to a target
    as if it were the credential."""
    return unmask_doc(doc, {})[1]


# Process-wide default box from the environment.
default_box = SecretBox()

def reencrypt_on_load(box: Any, on_disk: Any, save: Any, store: str) -> bool:
    """Write a store back once when its file still holds plaintext secrets and
    the box now has a key (ADR-0019): setting the key encrypts what was stored
    before it at the next start, not at the next edit. ``on_disk`` is the
    document as read from the file; ``save`` rewrites the file (it encrypts).
    Returns whether it rewrote. A box without ``needs_encryption`` (a test
    passthrough) never rewrites."""
    check = getattr(box, "needs_encryption", None)
    if check is None or not check(on_disk):
        return False
    save()
    import logging

    logging.getLogger("payprobe.secrets").info(
        "%s: encrypted secrets that were stored as plaintext before PAYPROBE_SECRET_KEY was set",
        store,
    )
    return True


#: ``PAYPROBE_ENV`` values that count as development: the auth gates and the
#: secret-key requirement relax only for these. Unset is NOT dev.
DEV_ENVS = frozenset({"dev", "development", "test", "local"})


def require_secret_key(service: str, box: SecretBox | None = None) -> None:
    """Refuse to start without ``PAYPROBE_SECRET_KEY`` outside dev (ADR-0019).

    Called once at startup by every service that writes secrets at rest. In a
    dev ``PAYPROBE_ENV`` a missing key only means plaintext files; anywhere else
    it raises, so a production deployment cannot store credentials in clear."""
    env = os.environ.get("PAYPROBE_ENV", "").strip().lower()
    if env in DEV_ENVS or (box or default_box).enabled:
        return
    raise RuntimeError(
        f"{service}: PAYPROBE_SECRET_KEY is required when PAYPROBE_ENV="
        f"{env or '(unset)'}; secrets would be stored as plaintext. Generate one "
        "with: openssl rand -base64 32 | tr '+/' '-_' (see deploy/.env.example), "
        "or set PAYPROBE_ENV=dev for local work."
    )
