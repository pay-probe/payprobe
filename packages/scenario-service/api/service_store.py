"""The service registry (ADR-0022): who a system is.

A *service* is a system the organisation owns and tests: a switch, an issuer
host, a fraud API. The record holds the facts no other resource holds: owner,
tier, lifecycle, what it depends on. **Where** the service is stays on its
connections: a connection names its service (``ConnectionDraft.service``) and
the per-environment values stay in the connection's override matrix. Which
scenarios cover a service is derived (``service_index``), never stored here.

A service holds no address and no secret, so this store does not encrypt and
``reencrypt_on_load`` does not apply to it.

Stored as one JSON document (``SERVICES`` env var or ``services.json`` beside
the other registries; ``:memory:`` in tests)::

    {"format": 1, "services": {name: {title, owner, tier, ...}}}

``format`` is the shape version. A file with a higher number was written by a
newer release: the store refuses to load it instead of dropping what it does
not understand. A file that is not valid JSON is refused too. The other
registries start empty in that case and overwrite the file on the next save;
this one never overwrites what it could not read.

The registry is empty on a fresh installation. Nothing seeds it.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

FORMAT = 1

#: A service name: the key, immutable. Lower-case letters, digits and ``-``,
#: 2 to 63 characters. ``connection_store._SERVICE_NAME_RE`` mirrors it.
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")

Tier = Literal["critical", "standard", "low"]
Lifecycle = Literal["planned", "active", "deprecated", "retired"]

TIERS: tuple[str, ...] = ("critical", "standard", "low")
LIFECYCLES: tuple[str, ...] = ("planned", "active", "deprecated", "retired")

MAX_TAGS = 20
MAX_LINKS = 20
MAX_DEPENDS_ON = 50


def check_name(name: str) -> str:
    if not NAME_RE.match(name or ""):
        raise ValueError(
            "a service name is lower-case letters, digits and '-', 2 to 63 "
            "characters, starting with a letter or digit"
        )
    return name


class ServiceLink(BaseModel):
    """A pointer a person follows: the repository, the runbook, a dashboard."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=1, max_length=500)

    @field_validator("url")
    @classmethod
    def _plain_http_url(cls, v: str) -> str:
        """``http`` or ``https`` only (the portal renders it as a link, so no
        ``javascript:``), and no user information: a registry record must not
        become a place where a credential is kept."""
        try:
            parts = urlsplit(v.strip())
        except ValueError:
            raise ValueError("url is not a valid URL")
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("url must be an http or https URL with a host")
        if parts.username is not None or parts.password is not None:
            raise ValueError(
                "url must not carry user information (user:password@host): "
                "a service record holds no credential"
            )
        return v.strip()


class ServiceDraft(BaseModel):
    """Editable fields of a service (everything except its name)."""

    model_config = ConfigDict(extra="forbid")

    #: Display name. The key (``name``) never changes; this one may.
    title: str = Field(default="", max_length=120)
    description: str = Field(default="", max_length=4000)
    #: Owning team, free text. Information only: it grants and restricts
    #: nothing (ADR-0022 Decision 4).
    owner: str = Field(default="", max_length=120)
    #: How to reach the owner, free text (a channel, a queue, a rota name).
    contact: str = Field(default="", max_length=200)
    tier: Tier = "standard"
    lifecycle: Lifecycle = "active"
    tags: list[str] = Field(default_factory=list, max_length=MAX_TAGS)
    links: list[ServiceLink] = Field(default_factory=list, max_length=MAX_LINKS)
    #: Names of the services this one calls. Checked against the registry on
    #: every save; a service cannot name itself. Cycles are legal.
    depends_on: list[str] = Field(default_factory=list, max_length=MAX_DEPENDS_ON)

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for tag in v:
            t = str(tag).strip()
            if not t:
                continue
            if len(t) > 40:
                raise ValueError("a tag is 40 characters at most")
            if t not in out:
                out.append(t)
        return out

    @field_validator("depends_on")
    @classmethod
    def _clean_depends_on(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for name in v:
            check_name(name)
            if name not in out:
                out.append(name)
        return out


class ServiceCreate(ServiceDraft):
    name: str

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return check_name(v)


class Service(ServiceDraft):
    """A stored service. Reads tolerate keys a newer release added."""

    model_config = ConfigDict(extra="ignore")

    name: str
    created_at: str | None = None
    updated_at: str | None = None


class ServiceExists(Exception):
    """A service with this name is already registered."""


class UnknownDependency(ValueError):
    """``depends_on`` names a service the registry does not hold."""

    def __init__(self, names: list[str]) -> None:
        super().__init__(f"depends_on names no registered service: {', '.join(names)}")
        self.names = names


class ServiceInUse(Exception):
    """A delete was refused: something still names the service."""

    def __init__(self, name: str, connections: list[str], services: list[str]) -> None:
        super().__init__(f"service '{name}' is still referenced")
        self.name = name
        self.connections = connections
        self.services = services


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ServiceStore:
    def __init__(self, path: str | None = None) -> None:
        self._lock = threading.Lock()
        self._path: Path | None = (
            Path(path) if path and path not in (":memory:", "") else None
        )
        self._services: dict[str, dict] = {}
        #: Bumped on every write; the derived index is rebuilt when it changes.
        self.revision = 0
        self._load()

    # -- persistence ---------------------------------------------------------

    def _load(self) -> None:
        if not (self._path and self._path.is_file()):
            return
        try:
            data = json.loads(self._path.read_text())
        except (json.JSONDecodeError, OSError) as exc:
            raise RuntimeError(
                f"service registry file {self._path} cannot be read ({exc}). "
                "Repair it or move it away; it is not overwritten."
            ) from exc
        fmt = data.get("format", 1) if isinstance(data, dict) else None
        if not isinstance(data, dict) or not isinstance(fmt, int) or fmt > FORMAT:
            raise RuntimeError(
                f"service registry file {self._path} has format {fmt!r}; this "
                f"release reads format {FORMAT} at most. It was written by a "
                "newer release and is not overwritten."
            )
        self._services = dict(data.get("services") or {})

    def _save(self) -> None:
        self.revision += 1
        if not self._path:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(json.dumps({"format": FORMAT, "services": self._services}, indent=2))
        tmp.replace(self._path)

    # -- read ----------------------------------------------------------------

    def exists(self, name: str) -> bool:
        return name in self._services

    def names(self) -> list[str]:
        return sorted(self._services)

    def list(self) -> list[Service]:
        return [Service(name=n, **doc) for n, doc in sorted(self._services.items())]

    def get(self, name: str) -> Service | None:
        doc = self._services.get(name)
        return Service(name=name, **doc) if doc is not None else None

    def dependents(self, name: str) -> list[str]:
        """The services whose ``depends_on`` names ``name``."""
        return sorted(
            n for n, doc in self._services.items() if name in (doc.get("depends_on") or [])
        )

    # -- write ---------------------------------------------------------------

    def _check_dependencies(self, name: str, draft: ServiceDraft) -> None:
        if name in draft.depends_on:
            raise ValueError("a service cannot depend on itself")
        unknown = [d for d in draft.depends_on if d not in self._services]
        if unknown:
            raise UnknownDependency(unknown)

    def create(self, name: str, draft: ServiceDraft) -> Service:
        check_name(name)
        with self._lock:
            if name in self._services:
                raise ServiceExists(name)
            self._check_dependencies(name, draft)
            now = _now()
            doc = {**draft.model_dump(), "created_at": now, "updated_at": now}
            self._services[name] = doc
            self._save()
        return Service(name=name, **doc)

    def update(self, name: str, draft: ServiceDraft) -> Service:
        with self._lock:
            existing = self._services.get(name)
            if existing is None:
                raise KeyError(name)
            self._check_dependencies(name, draft)
            doc = {
                **draft.model_dump(),
                "created_at": existing.get("created_at"),
                "updated_at": _now(),
            }
            self._services[name] = doc
            self._save()
        return Service(name=name, **doc)

    def delete(self, name: str, connections: list[str] | None = None) -> None:
        """Delete a service. Refused while a connection names it (the caller
        passes those names) or another service depends on it. No cascade."""
        with self._lock:
            if name not in self._services:
                raise KeyError(name)
            dependents = sorted(
                n for n, doc in self._services.items()
                if name in (doc.get("depends_on") or [])
            )
            if connections or dependents:
                raise ServiceInUse(name, sorted(connections or []), dependents)
            self._services.pop(name)
            self._save()
