"""The scope of one security run, and the guard that checks it where a
socket opens (ADR-0021).

A *scope* is what one approved authorisation record allows one run to do:
which endpoints, which techniques, which test card ranges, how much traffic
and until when. The orchestrator builds it when the run starts, signs it and
puts it in the run's environment under :data:`ENV_KEY`. The process that
opens the socket verifies the signature and checks every connect and every
send against it.

Two rules make the guard fail closed:

* **The scope travels with the object that connects.** The adapter registry
  verifies the scope once and binds it to itself, to the runner and to every
  adapter it builds. A reconnect loop, a task started elsewhere or a thread
  therefore still checks: it asks the instance, not the context.
* **A marker says "a security run is active".** The engine sets it for the
  whole run. A connect that carries no scope while the marker is set is
  refused. A site that was never taught about scopes cannot be used by a
  security run by accident.

Outside a security run :func:`guard_connect` returns what it was given. It
resolves nothing and changes nothing.

A host name on a record is approved together with the addresses it resolved
to at that moment. The guard resolves the name again, picks an address that
was approved and returns it: the caller connects to that address. A name
that now resolves elsewhere is refused.

Nothing here imports FastAPI or the worker. Card numbers are compared and
dropped: no error text, log line or return value of this module holds one.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from .redact import find_card_numbers

#: the key of the signed scope in a run's environment document.
ENV_KEY = "_security_scope"
SCOPE_VERSION = 1

#: ceilings no record and no scope may exceed (ADR-0021 Decision 7).
MAX_RPS = 50
MAX_REQUESTS = 20_000
MAX_DURATION_S = 1_800
#: a record is valid for at most this long after its approval.
RECORD_MAX_DAYS = 30

#: what a target may be. One host name or one address, one port.
SCHEMES = ("tcp", "http", "https")
#: node kinds a security run may contain (S2). ``code`` runs a subprocess,
#: ``relay`` belongs to participant flows; an unknown kind is refused too.
STEP_KINDS = frozenset(
    {"action", "http", "if", "switch", "loop", "wait", "merge", "init", "crypto", "call"}
)
#: adapter families a security run may dispatch to (S2).
ADAPTER_FAMILIES = frozenset({"tcp", "http"})

#: the ten checks of ADR-0021, by technique id.
TECHNIQUES = (
    "mac_tamper",
    "frame_fuzz",
    "duplicate",
    "cryptogram_replay",
    "webhook_forgery",
    "cross_tenant",
    "idempotency_conflict",
    "card_testing_burst",
    "data_leak",
    "tls_policy",
)
#: step options that are an attack, and the technique each belongs to. A new
#: attack option is added here first: every entry point then refuses it
#: outside a security run, and the worker refuses it without a scope.
#:
#: Only an option that makes outbound traffic hostile lives here. A passive
#: check (``data_leak`` inspects a response, it sends nothing hostile) has no
#: option and is gated by being a security run, not by a technique.
ATTACK_OPTIONS: dict[str, str] = {
    "tamper_after_mac": "mac_tamper",
    "forge_signature": "webhook_forgery",
    "use_other_tenant": "cross_tenant",
}

#: techniques with a built attack (ADR-0021 phase 2). An option whose technique
#: is here is applied by the worker; one not here is refused ``not_implemented``
#: even under a scope that lists it, so an unbuilt attack never runs silently.
#: ``data_leak`` is built but has no option (it is passive).
BUILT_TECHNIQUES: frozenset[str] = frozenset(
    {"mac_tamper", "webhook_forgery", "cross_tenant", "data_leak"}
)

#: domains of payment providers (ADR-0009). A target under one of them cannot
#: be approved. In code on purpose: a rule an operator can empty is no rule.
PROVIDER_DOMAINS = (
    "stripe.com",
    "adyen.com",
    "adyenpayments.com",
    "paypal.com",
    "cybersource.com",
    "visa.com",
)
#: API hosts of those providers. A target that resolves to the address of one
#: of them cannot be approved either.
PROVIDER_HOSTS = (
    "api.stripe.com",
    "checkout-test.adyen.com",
    "pal-test.adyen.com",
    "api-m.paypal.com",
    "api-m.sandbox.paypal.com",
    "api.cybersource.com",
    "apitest.cybersource.com",
    "api.visa.com",
    "sandbox.api.visa.com",
)


class ScopeError(Exception):
    """A security run was refused. ``reason`` is a stable code:

    ``scope_required``, ``bad_signature``, ``expired``, ``limit``,
    ``out_of_scope``, ``dns_changed``, ``card_out_of_range``,
    ``not_allowed``, ``not_implemented``, ``stopped``.

    The run never retries one: a refusal is an answer, not a fault."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(f"{reason}: {message}")
        self.reason = reason


@dataclass(frozen=True)
class Target:
    scheme: str
    host: str
    port: int
    addresses: tuple[str, ...]

    def label(self) -> str:
        return f"{self.scheme}://{self.host}:{self.port}"


@dataclass
class Scope:
    """A verified scope, plus what the run has used of it so far."""

    run_id: str
    record_id: str
    record_hash: str
    targets: tuple[Target, ...]
    techniques: frozenset[str]
    card_ranges: tuple[dict, ...]
    max_rps: int
    max_requests: int
    max_duration_s: int
    not_after: float
    starter: str
    approver: str
    loopback_only: bool = False
    # -- not signed: the state of this run in this process --------------------
    started_at: float = field(default_factory=time.monotonic)
    sent: int = 0
    #: set once the run must stop: ``(reason, message)``. Every later connect
    #: and send is refused with it.
    tripped: tuple[str, str] | None = None
    _next_send: float = 0.0

    def trip(self, reason: str, message: str) -> ScopeError:
        """Stop the run and return the error to raise. The first reason is
        kept: it is the one that explains the run."""
        if self.tripped is None:
            self.tripped = (reason, message)
        return ScopeError(*self.tripped)

    def check_live(self) -> None:
        """Refuse when the run is stopped, past its window or out of time."""
        if self.tripped is not None:
            raise ScopeError(*self.tripped)
        if time.time() > self.not_after:
            raise self.trip("expired", "the authorisation record is past its not_after")
        if time.monotonic() - self.started_at > self.max_duration_s:
            raise self.trip(
                "limit", f"the run passed its max_duration_s of {self.max_duration_s} s"
            )

    def allows(self, technique: str) -> bool:
        return technique in self.techniques

    @classmethod
    def refusing(cls, reason: str, message: str) -> Scope:
        """A scope that refuses everything, for an environment whose scope
        did not verify. The run then fails step by step with the reason,
        instead of running without a fence."""
        scope = cls("", "", "", (), frozenset(), (), 1, 1, 1, 0.0, "", "")
        scope.tripped = (reason, message)
        return scope


# -- signing ------------------------------------------------------------------

#: made once per process, used when ``PAYPROBE_SCOPE_KEY`` is not set: a scope
#: then verifies only in the process that signed it.
_PROCESS_KEY = secrets.token_bytes(32)


def key_is_shared() -> bool:
    """True when ``PAYPROBE_SCOPE_KEY`` is set, so another process (a load
    worker, a flow host) can verify what the orchestrator signed."""
    return bool(os.environ.get("PAYPROBE_SCOPE_KEY"))


def _key(key: bytes | None) -> bytes:
    if key is not None:
        return key
    configured = os.environ.get("PAYPROBE_SCOPE_KEY")
    return configured.encode() if configured else _PROCESS_KEY


def canonical(doc: Any) -> bytes:
    """The one byte form of a document that is hashed or signed."""
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def content_hash(doc: Any) -> str:
    return hashlib.sha256(canonical(doc)).hexdigest()


def _signature(doc: dict, key: bytes) -> str:
    body = {k: v for k, v in doc.items() if k != "sig"}
    return hmac.new(key, canonical(body), hashlib.sha256).hexdigest()


def sign_scope(doc: dict, key: bytes | None = None) -> dict:
    """``doc`` with its signature under ``sig``."""
    signed = {k: v for k, v in doc.items() if k != "sig"}
    signed["sig"] = _signature(signed, _key(key))
    return signed


def verify_scope(doc: Any, key: bytes | None = None) -> Scope:
    """The verified :class:`Scope` of a signed document, or :class:`ScopeError`."""
    if not isinstance(doc, dict) or not isinstance(doc.get("sig"), str):
        raise ScopeError("bad_signature", "the scope is not a signed scope document")
    if not hmac.compare_digest(doc["sig"], _signature(doc, _key(key))):
        raise ScopeError(
            "bad_signature",
            "the scope's signature does not verify in this process. A worker on "
            "another host needs the orchestrator's PAYPROBE_SCOPE_KEY; without that "
            "setting a scope is valid only inside the orchestrator",
        )
    try:
        if doc.get("v") != SCOPE_VERSION:
            raise ValueError(f"unknown scope version {doc.get('v')!r}")
        limits = doc["limits"]
        max_rps = int(limits["max_rps"])
        max_requests = int(limits["max_requests"])
        max_duration_s = int(limits["max_duration_s"])
        targets = tuple(
            Target(
                str(t["scheme"]).lower(),
                str(t["host"]).lower(),
                int(t["port"]),
                tuple(str(a) for a in t["addresses"]),
            )
            for t in doc["targets"]
        )
        scope = Scope(
            run_id=str(doc["run_id"]),
            record_id=str(doc["record_id"]),
            record_hash=str(doc["record_hash"]),
            targets=targets,
            techniques=frozenset(str(t) for t in doc.get("techniques") or ()),
            card_ranges=tuple(dict(r) for r in doc.get("test_card_ranges") or ()),
            max_rps=max_rps,
            max_requests=max_requests,
            max_duration_s=max_duration_s,
            not_after=float(doc["not_after"]),
            starter=str(doc.get("starter") or ""),
            approver=str(doc.get("approver") or ""),
            loopback_only=bool(doc.get("loopback_only")),
        )
    except (KeyError, TypeError, ValueError) as exc:
        reason = "limit" if "limits" in doc and _limits_broken(doc.get("limits")) else "bad_signature"
        raise ScopeError(reason, f"the scope document is not complete: {exc!r}") from exc
    problem = limits_problem(max_rps, max_requests, max_duration_s)
    if problem:
        raise ScopeError("limit", problem)
    if time.time() > scope.not_after:
        raise ScopeError("expired", "the authorisation record is past its not_after")
    return scope


def _limits_broken(limits: Any) -> bool:
    if not isinstance(limits, dict):
        return True
    return any(k not in limits for k in ("max_rps", "max_requests", "max_duration_s"))


def limits_problem(max_rps: Any, max_requests: Any, max_duration_s: Any) -> str | None:
    """Why these limits are not acceptable, or None. The ceilings are in
    code: a record cannot raise them and a signed scope cannot either."""
    for name, value, ceiling in (
        ("max_rps", max_rps, MAX_RPS),
        ("max_requests", max_requests, MAX_REQUESTS),
        ("max_duration_s", max_duration_s, MAX_DURATION_S),
    ):
        if isinstance(value, bool) or not isinstance(value, int):
            return f"{name} must be a whole number"
        if value < 1:
            return f"{name} must be at least 1"
        if value > ceiling:
            return f"{name} is {value}; the ceiling is {ceiling}"
    return None


def scope_from_env(env: Any) -> Scope | None:
    """The scope an environment document carries: None when it carries none,
    a verified scope, or a scope that refuses everything when the one it
    carries does not verify."""
    if not isinstance(env, dict) or ENV_KEY not in env:
        return None
    try:
        return verify_scope(env[ENV_KEY])
    except ScopeError as exc:
        return Scope.refusing(exc.reason, str(exc).partition(": ")[2])


# -- the marker: a security run is active in this context ----------------------

_ACTIVE: contextvars.ContextVar[Scope | None] = contextvars.ContextVar(
    "payprobe_security_scope", default=None
)


@contextlib.contextmanager
def active(scope: Scope | None) -> Iterator[None]:
    """Mark the current context as inside a security run. Tasks started
    inside inherit the marker. With ``None`` this does nothing."""
    if scope is None:
        yield
        return
    token = _ACTIVE.set(scope)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def is_active() -> bool:
    return _ACTIVE.get() is not None


#: the attack techniques active for the step the current task is running
#: (ADR-0021 phase 2). Set per step by the runner, read at the send site by the
#: adapter, so an attack transform is bound to one step, not a pooled adapter.
_STEP_ATTACKS: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "payprobe_security_attacks", default=frozenset()
)


@contextlib.contextmanager
def applying(attacks: Any) -> Iterator[None]:
    """Mark the techniques the current step applies. Tasks started inside
    inherit them. Empty (or no scope) is the no-op."""
    attacks = frozenset(attacks or ())
    if not attacks:
        yield
        return
    token = _STEP_ATTACKS.set(attacks)
    try:
        yield
    finally:
        _STEP_ATTACKS.reset(token)


def current_attacks() -> frozenset[str]:
    """The attack techniques active for the step running now. Empty outside a
    security run or on a step that applies none."""
    return _STEP_ATTACKS.get()


def _unscoped(what: str) -> ScopeError:
    return ScopeError(
        "scope_required",
        f"a security run is active and {what} carries no scope. Only tcp and "
        "http steps run inside a security run",
    )


def guard_unscoped(host: Any = "", port: Any = "", *, what: str = "this connection") -> None:
    """The guard of a site a security run may not use (a broker client, a
    database pool, a subprocess, a simulator's own outbound call). Outside a
    security run it does nothing. Inside one it refuses."""
    if _ACTIVE.get() is not None:
        target = f" to {host}:{port}" if host else ""
        raise _unscoped(f"{what}{target}")


# -- resolving ----------------------------------------------------------------


async def _system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=0, proto=0)
    out: list[str] = []
    for info in infos:
        addr = info[4][0]
        if addr not in out:
            out.append(addr)
    return out


#: ``async (host, port) -> [addresses]``. Tests replace it.
RESOLVER: Callable[[str, int], Awaitable[list[str]]] = _system_resolver


def _as_address(host: str) -> str | None:
    try:
        return str(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        return None


async def resolve_host(host: str, port: int) -> list[str]:
    """The addresses of a host, normalised. An address literal is itself.
    Raises ``OSError`` when the name does not resolve."""
    literal = _as_address(host)
    if literal is not None:
        return [literal]
    found = await RESOLVER(host, port)
    out: list[str] = []
    for addr in found:
        norm = _as_address(str(addr)) or str(addr)
        if norm not in out:
            out.append(norm)
    return out


def is_loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def all_loopback(addresses: Any) -> bool:
    """True when there is at least one address and every one is loopback. A
    host name is not an address: resolve it first."""
    addresses = list(addresses or [])
    return bool(addresses) and all(is_loopback(str(a)) for a in addresses)


def provider_host(host: str) -> str | None:
    """The provider domain a host belongs to, or None."""
    h = str(host or "").strip().lower().rstrip(".")
    for domain in PROVIDER_DOMAINS:
        if h == domain or h.endswith("." + domain):
            return domain
    return None


# -- the guard ----------------------------------------------------------------


async def guard_connect(
    host: str, port: int, scope: Scope | None = None, *, scheme: str | None = None
) -> tuple[str, int]:
    """Check one outbound connect and return the ``(address, port)`` to dial.

    Without a scope and outside a security run: returns ``(host, port)``
    unchanged. With a scope: the endpoint must be on the record, and the
    address returned is one the record was approved with."""
    if scope is None:
        if _ACTIVE.get() is None:
            return host, port
        raise _unscoped(f"the connect to {host}:{port}")
    scope.check_live()
    name = str(host).strip().lower()
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise ScopeError("out_of_scope", f"{host}:{port} is not an endpoint") from None
    target = next(
        (
            t
            for t in scope.targets
            if t.host == name and t.port == port and (scheme is None or t.scheme == scheme.lower())
        ),
        None,
    )
    if target is None:
        shown = f"{scheme.lower()}://{name}:{port}" if scheme else f"{name}:{port}"
        raise ScopeError(
            "out_of_scope",
            f"{shown} is not a target of authorisation record {scope.record_id}",
        )
    try:
        now = await resolve_host(name, port)
    except OSError:
        now = []
    address = next((a for a in now if a in target.addresses), None)
    if address is None:
        raise ScopeError(
            "dns_changed",
            f"{name} does not resolve to an address the record was approved with "
            f"({', '.join(target.addresses) or 'none'}). Create and approve a new record",
        )
    if scope.loopback_only and not is_loopback(address):
        raise ScopeError(
            "out_of_scope",
            f"{name}:{port} is not a loopback address, and this installation's "
            "identities are not trusted (dev mode): only loopback targets may be attacked",
        )
    return address, port


def in_card_ranges(digits: str, ranges: Any) -> bool:
    """True when a card number starts with the BIN of one of the ranges, and
    has that range's length when the range names one."""
    for r in ranges or ():
        prefix = "".join(c for c in str(r.get("bin") or "") if c.isdigit())
        if not prefix or not digits.startswith(prefix):
            continue
        length = r.get("length")
        if not length or len(digits) == int(length):
            return True
    return False


def check_cards(scope: Scope, payload: Any) -> None:
    """Refuse a payload that holds a card number outside the record's test
    ranges, and stop the run. Used on the request a step asked for and again
    on the message as built, since a template may add a card field."""
    for where, digits in find_card_numbers(payload):
        if not in_card_ranges(digits, scope.card_ranges):
            raise scope.trip(
                "card_out_of_range",
                f"a card number at {where or 'the payload'} is outside the test card "
                "ranges of the authorisation record. The run is stopped. Use a card "
                "from a registered test BIN range",
            )


async def guard_send(scope: Scope | None, payload: Any) -> None:
    """Check one outbound request of a security run before it is sent: the
    run is live, the request limit and the rate hold, and every card number
    in the payload is inside the record's test ranges.

    A card outside the ranges stops the run. The error names the kind and
    the place, never the number."""
    if scope is None:
        if _ACTIVE.get() is None:
            return
        raise _unscoped("this request")
    scope.check_live()
    check_cards(scope, payload)
    if scope.sent >= scope.max_requests:
        raise scope.trip(
            "limit", f"the run reached its max_requests of {scope.max_requests}"
        )
    scope.sent += 1
    # pace: one send every 1/max_rps seconds, measured from the last slot
    now = time.monotonic()
    wait = scope._next_send - now
    scope._next_send = max(now, scope._next_send) + 1.0 / scope.max_rps
    if wait > 0:
        await asyncio.sleep(wait)


# -- attack options -----------------------------------------------------------


def attack_options(step: Any) -> list[tuple[str, str]]:
    """The attack options one step asks for, as ``(option, technique)``. An
    option lives on the step or in its ``config``. A false value is off."""
    if not isinstance(step, dict):
        return []
    out: list[tuple[str, str]] = []
    config = step.get("config") if isinstance(step.get("config"), dict) else {}
    for option, technique in ATTACK_OPTIONS.items():
        if step.get(option) or config.get(option):
            out.append((option, technique))
    return out


def require_technique(step: Any, scope: Scope | None) -> None:
    """Refuse a step that asks for an attack option unless a verified scope
    lists its technique. This is the check at the point of use: it holds on
    every entry point, because every entry point runs the same worker code.

    A built technique (:data:`BUILT_TECHNIQUES`) under a scope that lists it
    returns cleanly: the worker then applies the attack. An option whose
    technique is not built yet is refused ``not_implemented`` — never ignored
    silently."""
    for option, technique in attack_options(step):
        if scope is None or scope.tripped is not None or not scope.allows(technique):
            raise ScopeError(
                "scope_required",
                f"step option {option!r} is an attack ({technique}). It runs only "
                "inside a security run whose authorisation record lists that technique",
            )
        if technique not in BUILT_TECHNIQUES:
            raise ScopeError(
                "not_implemented",
                f"step option {option!r} ({technique}) is not built yet in this version",
            )


def active_attacks(step: Any, scope: Scope | None) -> set[str]:
    """The built attack techniques this step applies under ``scope``. Empty
    without a scope. Read after :func:`require_technique` has refused any
    option the scope does not allow, so this only ever returns allowed ones."""
    if scope is None or scope.tripped is not None:
        return set()
    return {
        technique
        for option, technique in attack_options(step)
        if technique in BUILT_TECHNIQUES and scope.allows(technique)
    }


def find_attack_options(doc: Any, _path: str = "", _depth: int = 0) -> list[str]:
    """Where a scenario, a flow, a network or a simulator document asks for
    an attack option: paths like ``steps[1].config.tamper_after_mac``.

    Steps and nodes are looked at, with their ``config``; sub-scenarios
    under ``subflows`` too. Payloads are not: a field of a message may have
    any name."""
    if _depth > 8 or not isinstance(doc, dict):
        return []
    out: list[str] = []

    def here(holder: dict, path: str) -> None:
        for option in ATTACK_OPTIONS:
            if holder.get(option):
                out.append(f"{path}{option}")

    here(doc, f"{_path}." if _path else "")
    if isinstance(doc.get("config"), dict):
        here(doc["config"], f"{_path}.config." if _path else "config.")
    for key in ("steps", "nodes"):
        items = doc.get(key)
        if isinstance(items, list):
            for i, item in enumerate(items):
                base = f"{_path}.{key}[{i}]" if _path else f"{key}[{i}]"
                out.extend(find_attack_options(item, base, _depth + 1))
    subflows = doc.get("subflows")
    if isinstance(subflows, dict):
        for name, sub in subflows.items():
            base = f"{_path}.subflows.{name}" if _path else f"subflows.{name}"
            out.extend(find_attack_options(sub, base, _depth + 1))
    return out
