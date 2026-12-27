"""What a security run may contain and where it would connect (ADR-0021
Decision 3), decided before anything starts.

The functions here read documents and answer with a list or a
:class:`Refusal`. They open no socket, except :func:`freeze_targets` and
:func:`addresses_now`, which ask the resolver for the addresses of a name.

This is the *first* of the two checks. It exists so a person reads the reason
before a run starts. The check that holds is the second one: the guard in
``payprobe_common/security_scope.py``, called where the socket opens.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

from payprobe_common import security_scope as sc
from payprobe_common.redact import redact_text
from worker.adapters.registry import ADAPTER_MAP, AdapterRegistry, scoped_classes


class Refusal(Exception):
    """The run or the record is refused. ``status`` is the HTTP answer."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Endpoint:
    scheme: str
    host: str
    port: int
    #: what in the run connects there, for the refusal text
    what: str

    def label(self) -> str:
        return f"{self.scheme}://{self.host}:{self.port}"


# -- records ------------------------------------------------------------------

_HOST_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_RECORD_FIELDS = {
    "name", "owner", "environment", "targets", "techniques", "test_card_ranges",
    "not_before", "not_after", "limits",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: Any, field: str) -> datetime:
    """An ISO 8601 time with an offset, as UTC."""
    if not isinstance(value, str) or not value.strip():
        raise Refusal(400, f"{field} must be an ISO 8601 time, for example 2027-01-05T18:00:00Z")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise Refusal(400, f"{field} is not an ISO 8601 time: {value!r}") from None
    if parsed.tzinfo is None:
        raise Refusal(400, f"{field} needs an offset or a Z: {value!r}")
    return parsed.astimezone(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def clean_host(host: Any) -> str:
    """One host name or one address literal, lower case. No wildcard, no
    range, no CIDR, no port, no path."""
    text = str(host or "").strip().lower().rstrip(".")
    if not text:
        raise Refusal(400, "a target needs a host")
    try:
        return str(ipaddress.ip_address(text.strip("[]")))
    except ValueError:
        pass
    labels = text.split(".")
    # a name's last label holds a letter: "10.0.0.1-9" and "10.0.0" are not names
    named = all(_HOST_LABEL.match(label) for label in labels) and re.search("[a-z]", labels[-1])
    if len(text) > 253 or not named:
        raise Refusal(
            400,
            f"target host {text!r} is not one host name or one address. A wildcard, "
            "a range, a CIDR block, a port or a path cannot be a target",
        )
    return text


def clean_target(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise Refusal(400, "a target is {scheme, host, port}")
    scheme = str(raw.get("scheme") or "").strip().lower()
    if scheme not in sc.SCHEMES:
        raise Refusal(400, f"target scheme must be one of {', '.join(sc.SCHEMES)}")
    host = clean_host(raw.get("host"))
    port = raw.get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise Refusal(400, f"target port must be a whole number from 1 to 65535 ({host})")
    domain = sc.provider_host(host)
    if domain:
        raise Refusal(
            400,
            f"{host} belongs to a payment provider ({domain}). A provider is never a "
            "target: point the record at the provider simulator instead",
        )
    return {"scheme": scheme, "host": host, "port": port}


def clean_record(doc: Any, bin_ranges: dict[str, dict]) -> dict:
    """The content of a new draft, checked. ``bin_ranges`` is the registry's
    BIN ranges by name: the record names them, and their values are copied in
    here so the approver sees exactly what will be signed."""
    if not isinstance(doc, dict):
        raise Refusal(400, "an authorisation record is a JSON object")
    unknown = sorted(set(doc) - _RECORD_FIELDS)
    if unknown:
        raise Refusal(400, f"unknown field(s) on an authorisation record: {', '.join(unknown)}")
    # a record and its audit rows are never deleted: free text is scanned for
    # card numbers before it is kept
    name = redact_text(str(doc.get("name") or "").strip())[:200]
    owner = redact_text(str(doc.get("owner") or "").strip())[:200]
    environment = str(doc.get("environment") or "").strip()
    if not name or not owner or not environment:
        raise Refusal(400, "an authorisation record needs a name, an owner and an environment")
    if len(environment) > 200 or redact_text(environment) != environment:
        # the name is kept as typed (it must match the registry key), so a
        # value the redactor would change is refused instead of stored
        raise Refusal(400, "environment must be the name of a registry environment. "
                           "This value is too long or looks like card data")

    raw_targets = doc.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets:
        raise Refusal(400, "an authorisation record needs at least one target")
    if len(raw_targets) > 50:
        raise Refusal(400, "an authorisation record holds at most 50 targets")
    targets: list[dict] = []
    for raw in raw_targets:
        target = clean_target(raw)
        if target not in targets:
            targets.append(target)

    techniques = doc.get("techniques") or []
    if not isinstance(techniques, list) or any(t not in sc.TECHNIQUES for t in techniques):
        raise Refusal(400, f"techniques must be from: {', '.join(sc.TECHNIQUES)}")

    names = doc.get("test_card_ranges") or []
    if not isinstance(names, list) or any(not isinstance(n, str) for n in names):
        raise Refusal(400, "test_card_ranges is a list of registered BIN range names")
    ranges: list[dict] = []
    for range_name in dict.fromkeys(names):
        found = bin_ranges.get(range_name)
        if not isinstance(found, dict) or not str(found.get("bin") or "").strip():
            raise Refusal(
                400,
                f"no test BIN range named {range_name!r} is registered. Register it under "
                "Test data first: a record names ranges, it does not define them",
            )
        ranges.append({
            "name": range_name,
            "bin": "".join(c for c in str(found["bin"]) if c.isdigit()),
            "length": found.get("length"),
            "brand": found.get("brand") or "",
        })

    limits = doc.get("limits") if isinstance(doc.get("limits"), dict) else {}
    limits = {
        "max_rps": limits.get("max_rps", 5),
        "max_requests": limits.get("max_requests", 1000),
        "max_duration_s": limits.get("max_duration_s", 300),
    }
    problem = sc.limits_problem(**limits)
    if problem:
        raise Refusal(400, problem)

    now = _now()
    not_before = parse_time(doc["not_before"], "not_before") if doc.get("not_before") else now
    not_after = parse_time(doc.get("not_after"), "not_after")
    if not_after <= now:
        raise Refusal(400, "not_after is in the past")
    if not_after <= not_before:
        raise Refusal(400, "not_after must be later than not_before")
    return {
        "name": name, "owner": owner, "environment": environment,
        "targets": targets, "techniques": list(dict.fromkeys(techniques)),
        "test_card_ranges": ranges, "limits": limits,
        "not_before": iso(not_before), "not_after": iso(not_after),
    }


def window_problem(record: dict, *, approving: bool = False) -> str | None:
    """Why a record cannot be used now, or None."""
    now = _now()
    not_after = parse_time(record.get("not_after"), "not_after")
    if now > not_after:
        return f"the record expired at {record.get('not_after')}"
    if approving:
        latest = now + timedelta(days=sc.RECORD_MAX_DAYS)
        if not_after > latest:
            return (
                f"not_after is more than {sc.RECORD_MAX_DAYS} days after the approval. "
                "Create a record with a shorter window"
            )
        return None
    if now < parse_time(record.get("not_before"), "not_before"):
        return f"the record is not valid before {record.get('not_before')}"
    return None


async def freeze_targets(targets: list[dict]) -> tuple[list[dict], list[str]]:
    """Each target with the addresses its host resolves to now. These
    addresses are approved with the record: the guard connects to no other.

    Refuses a target that does not resolve, and one that shares an address
    with a provider's API host. Returns the frozen targets and the provider
    hosts that could not be resolved for that comparison: the name rule of
    :func:`clean_target` still held for them."""
    provider_addresses: dict[str, str] = {}
    unresolved: list[str] = []
    for host in sc.PROVIDER_HOSTS:
        try:
            for address in await sc.resolve_host(host, 443):
                provider_addresses.setdefault(address, host)
        except OSError:
            unresolved.append(host)
    frozen: list[dict] = []
    for target in targets:
        host, port = target["host"], target["port"]
        if sc.provider_host(host):
            raise Refusal(400, f"{host} belongs to a payment provider and cannot be approved")
        try:
            addresses = await sc.resolve_host(host, port)
        except OSError:
            addresses = []
        if not addresses:
            raise Refusal(
                400,
                f"target {host} does not resolve to an address now. A record is approved "
                "with the addresses of its targets",
            )
        for address in addresses:
            if address in provider_addresses and not sc.is_loopback(address):
                raise Refusal(
                    400,
                    f"target {host} resolves to the address of {provider_addresses[address]}, "
                    "a payment provider. It cannot be approved",
                )
        frozen.append({**target, "addresses": sorted(addresses)})
    return frozen, unresolved


def not_loopback(targets: list[dict]) -> list[str]:
    """Targets with an address that is not loopback."""
    return [
        f"{t['scheme']}://{t['host']}:{t['port']}"
        for t in targets
        if not sc.all_loopback(t.get("addresses"))
    ]


# -- the run ------------------------------------------------------------------


def _all_scenarios(scenarios: list[dict]) -> list[tuple[str, dict]]:
    """Every scenario document of a run with a name for messages: the
    scenarios and the sub-scenarios their ``call`` nodes run."""
    out: list[tuple[str, dict]] = []
    seen: set[int] = set()

    def walk(doc: dict, label: str, depth: int) -> None:
        if not isinstance(doc, dict) or id(doc) in seen or depth > 8:
            return
        seen.add(id(doc))
        out.append((label, doc))
        for sid, sub in (doc.get("subflows") or {}).items():
            walk(sub, f"{label} > {sub.get('name') or sid}" if isinstance(sub, dict) else label,
                 depth + 1)

    for scenario in scenarios:
        walk(scenario, str(scenario.get("name") or scenario.get("id") or "scenario"), 0)
    return out


def step_problems(scenarios: list[dict], techniques: list[str]) -> None:
    """Refuse a run whose steps a security run may not contain: a kind
    outside the list (S2), a step pinned to another environment, an attack
    option whose technique the record does not list."""
    for label, scenario in _all_scenarios(scenarios):
        for step in scenario.get("steps") or []:
            if not isinstance(step, dict):
                continue
            sid = step.get("id") or "?"
            kind = step.get("kind", "action")
            if kind not in sc.STEP_KINDS:
                raise Refusal(
                    400,
                    f"step '{sid}' of '{label}' is a '{kind}' node. A security run holds "
                    f"only these kinds: {', '.join(sorted(sc.STEP_KINDS))}",
                )
            if step.get("environment_override"):
                raise Refusal(
                    400,
                    f"step '{sid}' of '{label}' is pinned to environment "
                    f"'{step['environment_override']}'. A security run uses the one "
                    "environment its authorisation record names",
                )
            for option, technique in sc.attack_options(step):
                if technique not in techniques:
                    raise Refusal(
                        403,
                        f"step '{sid}' of '{label}' uses {option} ({technique}), and the "
                        "authorisation record does not list that technique",
                    )


_TOKEN = "${"


def _url_endpoint(url: Any, what: str) -> Endpoint:
    text = str(url or "").strip()
    head = text.split("?", 1)[0]
    scheme, sep, rest = head.partition("://")
    authority = rest.split("/", 1)[0] if sep else head.split("/", 1)[0]
    if _TOKEN in authority or (sep and _TOKEN in scheme):
        raise Refusal(
            400,
            f"{what} has a URL whose host is a variable ({head!r}). A security run "
            "must know every host before it starts: write the host in the URL, or "
            "use an http connection",
        )
    parts = urlsplit(text)
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https") or not parts.hostname:
        raise Refusal(400, f"{what} has no full http or https URL")
    try:
        port = parts.port or {"http": 80, "https": 443}[scheme]
    except ValueError:
        raise Refusal(400, f"{what} has a URL with a port that is not a number") from None
    return Endpoint(scheme, parts.hostname.lower(), port, what)


def _adapter_endpoints(cfg: dict, what: str, env_mock: bool) -> list[Endpoint]:
    """Where one resolved adapter configuration connects."""
    if env_mock or cfg.get("mock"):
        raise Refusal(
            400,
            f"{what} runs in mock mode. A security run tests a real endpoint: a mock "
            "answer would prove nothing",
        )
    if cfg.get("external"):
        raise Refusal(
            403,
            f"{what} is marked external: it is a real provider's endpoint. A provider "
            "is never a target; use the provider simulator",
        )
    impl = cfg.get("adapter") or cfg.get("type")
    cls = ADAPTER_MAP.get(str(impl))
    if cls is None or cls not in scoped_classes():
        raise Refusal(
            400,
            f"{what} uses the '{impl}' adapter. A security run reaches a target through "
            "a tcp or an http connection only",
        )
    if cls is ADAPTER_MAP.get("http"):
        out = [_url_endpoint(cfg.get("base_url"), what)]
        auth = cfg.get("authentication") or {}
        if isinstance(auth, dict) and auth.get("type") == "oauth2_client_credentials":
            out.append(_url_endpoint(auth.get("token_url"), f"the token URL of {what}"))
        return out
    host = str(cfg.get("host") or "").strip().lower()
    try:
        port = int(cfg.get("port"))
    except (TypeError, ValueError):
        port = 0
    if not host or not port or _TOKEN in host:
        raise Refusal(400, f"{what} has no host and port")
    return [Endpoint("tcp", host, port, what)]


def run_endpoints(env: dict, scenarios: list[dict]) -> list[Endpoint]:
    """Every endpoint the run would connect to, after the connections, the
    override matrix and the variables were resolved into ``env``.

    Uses the worker's own ``AdapterRegistry`` to resolve ``extends`` and
    ``adapter_defaults``, so this reads a target exactly as the run will."""
    registry = AdapterRegistry({k: v for k, v in env.items() if k != sc.ENV_KEY})
    env_mock = env.get("mode") == "mock"
    adapters = env.get("adapters") or {}
    out: list[Endpoint] = []
    done: set[str] = set()
    for label, scenario in _all_scenarios(scenarios):
        for step in scenario.get("steps") or []:
            if not isinstance(step, dict):
                continue
            sid = step.get("id") or "?"
            kind = step.get("kind", "action")
            if kind == "http":
                cfg = step.get("config") or {}
                what = f"http step '{sid}' of '{label}'"
                out.append(_url_endpoint(cfg.get("url"), what))
                auth = cfg.get("authentication") or {}
                if isinstance(auth, dict) and auth.get("type") == "oauth2_client_credentials":
                    out.append(_url_endpoint(auth.get("token_url"), f"the token URL of {what}"))
                continue
            if kind != "action":
                continue
            target = str(step.get("target") or "")
            if target in done:
                continue
            done.add(target)
            what = f"connection '{target}' (step '{sid}' of '{label}')"
            if target not in adapters:
                raise Refusal(
                    400,
                    f"step '{sid}' of '{label}' targets '{target}', which the environment "
                    "does not define and no connection provides",
                )
            try:
                cfg = registry._config_for(target)
            except ValueError as exc:
                raise Refusal(400, f"{what}: {exc}") from exc
            if cfg.get("adapter") == "group" or cfg.get("members"):
                members = cfg.get("members") or []
                if not members:
                    raise Refusal(400, f"group '{target}' has no member")
                for member in members:
                    mcfg = member.get("config") if isinstance(member, dict) else None
                    mname = member.get("connection") if isinstance(member, dict) else "?"
                    out.extend(_adapter_endpoints(
                        mcfg if isinstance(mcfg, dict) else {},
                        f"connection '{mname}' of group '{target}'", env_mock))
                continue
            if not (cfg.get("adapter") or cfg.get("type")):
                cfg = {**cfg, "adapter": target}
            out.extend(_adapter_endpoints(cfg, what, env_mock))
    return out


def match_targets(endpoints: list[Endpoint], record: dict) -> list[dict]:
    """The record targets the run uses. An endpoint that is on no record
    target is the 403 of Decision 3, and names the endpoint."""
    used: list[dict] = []
    for ep in endpoints:
        target = next(
            (t for t in record.get("targets") or []
             if t["scheme"] == ep.scheme and t["host"] == ep.host and int(t["port"]) == ep.port),
            None,
        )
        if target is None:
            raise Refusal(
                403,
                f"{ep.label()} is not a target of authorisation record "
                f"'{record.get('name')}' ({ep.what}). Nothing was started",
            )
        if target not in used:
            used.append(target)
    return used


async def addresses_now(used: list[dict], loopback_only: bool) -> None:
    """Refuse the start when a target no longer resolves to an address it
    was approved with, or is not loopback where only loopback is allowed.
    The guard decides again at the connect; this is the readable answer."""
    for target in used:
        host, port = target["host"], target["port"]
        try:
            now = await sc.resolve_host(host, port)
        except OSError:
            now = []
        approved = [a for a in now if a in (target.get("addresses") or [])]
        if not approved:
            raise Refusal(
                409,
                f"{host} resolves to {', '.join(now) or 'nothing'} now, and the record was "
                f"approved with {', '.join(target.get('addresses') or []) or 'no address'}. "
                "Create and approve a new record",
            )
        if loopback_only and not sc.all_loopback(approved):
            raise Refusal(
                403,
                f"{host}:{port} is not a loopback address. Identities on this installation "
                "are not trusted (dev mode), so only loopback targets may be attacked",
            )


def scope_document(run_id: str, record: dict, starter: str, loopback_only: bool) -> dict:
    """The unsigned scope of one run: what the record allows, by value."""
    return {
        "v": sc.SCOPE_VERSION,
        "run_id": run_id,
        "record_id": record["id"],
        "record_hash": record.get("content_hash") or "",
        "targets": [
            {"scheme": t["scheme"], "host": t["host"], "port": int(t["port"]),
             "addresses": list(t.get("addresses") or [])}
            for t in record.get("targets") or []
        ],
        "techniques": list(record.get("techniques") or []),
        "test_card_ranges": [
            {"bin": r.get("bin"), "length": r.get("length")}
            for r in record.get("test_card_ranges") or []
        ],
        "limits": dict(record.get("limits") or {}),
        "not_after": parse_time(record.get("not_after"), "not_after").timestamp(),
        "starter": starter,
        "approver": str(record.get("approved_by") or ""),
        "loopback_only": bool(loopback_only),
    }
