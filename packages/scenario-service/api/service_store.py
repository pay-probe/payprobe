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

    {"format": 1, "services": {name: {title, owner, tier, ..., builds}}}

``builds`` says which build of the service is deployed in an environment
(Decision 42): ``{environment: {version, source, set_by, set_at}}``. It is
declared by a caller and verified by nothing. Only :meth:`ServiceStore.set_build`
and :meth:`ServiceStore.delete_build` write it; a save of the record keeps it.
The key is additive: a file written before it existed reads as before.

``format`` is the shape version. A file with a higher number was written by a
newer release: the store refuses to load it instead of dropping what it does
not understand. A file that is not valid JSON is refused too. The other
registries start empty in that case and overwrite the file on the next save;
this one never overwrites what it could not read.

Many records are written at once by :meth:`ServiceStore.import_services`
(Decision 51): the whole batch is checked first and written in one save, or
nothing is written.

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
#: Environments a service may hold a declared build for.
MAX_BUILDS = 50
MAX_BUILD_TEXT = 200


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


class BuildDraft(BaseModel):
    """What a caller declares: the build deployed in one environment."""

    model_config = ConfigDict(extra="forbid")

    #: A version, a tag, a commit: whatever names the build for its owner.
    version: str = Field(min_length=1, max_length=MAX_BUILD_TEXT)
    #: Where the value comes from (a pipeline, a repository, a person's note).
    source: str = Field(default="", max_length=MAX_BUILD_TEXT)

    @field_validator("version", "source")
    @classmethod
    def _one_line(cls, v: str) -> str:
        text = str(v).strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
            raise ValueError("no control characters (one line of text)")
        return text

    @field_validator("version")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v:
            raise ValueError("version must not be blank")
        return v

    @field_validator("source")
    @classmethod
    def _no_credential(cls, v: str) -> str:
        """A source may be a URL (a pipeline run, a commit). Like a link, it
        must not carry user information: the record holds no credential."""
        if "://" not in v:
            return v
        try:
            parts = urlsplit(v)
        except ValueError:
            return v
        if parts.username is not None or parts.password is not None:
            raise ValueError(
                "source must not carry user information (user:password@host): "
                "a service record holds no credential"
            )
        return v


class ServiceBuild(BaseModel):
    """A stored build declaration. ``set_by`` and ``set_at`` say who declared
    this version first, and when; the store sets both."""

    model_config = ConfigDict(extra="ignore")

    version: str = ""
    source: str = ""
    set_by: str = ""
    set_at: str | None = None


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
    #: Declared build per environment (Decision 42). Not part of the draft.
    builds: dict[str, ServiceBuild] = Field(default_factory=dict)


class ServiceExists(Exception):
    """A service with this name is already registered."""


class UnknownDependency(ValueError):
    """``depends_on`` names a service the registry does not hold."""

    def __init__(self, names: list[str]) -> None:
        super().__init__(f"depends_on names no registered service: {', '.join(names)}")
        self.names = names


class TooManyBuilds(ValueError):
    """A service holds a build for ``MAX_BUILDS`` environments already."""

    def __init__(self, name: str) -> None:
        super().__init__(
            f"service '{name}' holds a build for {MAX_BUILDS} environments, the most "
            "it may; delete one first"
        )


#: What an import does with one entry (Decision 53). ``conflict`` and
#: ``invalid`` block the whole batch.
ImportAction = Literal["create", "replace", "skip", "unchanged", "conflict", "invalid"]
OnConflict = Literal["fail", "skip", "replace"]
BLOCKING_ACTIONS: tuple[str, ...] = ("conflict", "invalid")


class ImportOutcome(BaseModel):
    """What an import does, or would do, with one service."""

    action: ImportAction
    #: The fields that differ from the stored record, for a name that exists.
    changes: list[str] = Field(default_factory=list)
    #: Why the entry is ``invalid``.
    problems: list[str] = Field(default_factory=list)


class ServiceInUse(Exception):
    """A delete was refused: something still names the service."""

    def __init__(self, name: str, connections: list[str], services: list[str]) -> None:
        super().__init__(f"service '{name}' is still referenced")
        self.name = name
        self.connections = connections
        self.services = services


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _draft_differences(stored: dict, wanted: dict) -> list[str]:
    """The editable fields in which a stored document differs from a draft's
    dump. The stored document is read through the same model, so a default a
    newer field would add does not read as a difference."""
    fields = ServiceDraft.model_fields
    try:
        current = ServiceDraft(**{k: v for k, v in stored.items() if k in fields}).model_dump()
    except ValueError:
        return sorted(fields)
    return [k for k in fields if current.get(k) != wanted.get(k)]


def _overwritten(existing: dict, draft: ServiceDraft, now: str) -> dict:
    """The document a save of ``draft`` over ``existing`` stores. The draft
    does not carry the builds or the creation time: both are kept. A save of
    the record and a replacing import write through here, so neither can
    drop what the other keeps."""
    doc = {
        **draft.model_dump(),
        "created_at": existing.get("created_at"),
        "updated_at": now,
    }
    if existing.get("builds"):
        doc["builds"] = existing["builds"]
    return doc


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
            doc = _overwritten(existing, draft, _now())
            self._services[name] = doc
            self._save()
        return Service(name=name, **doc)

    def _plan_import(
        self, drafts: dict[str, ServiceDraft], on_conflict: str, also_named: set[str],
    ) -> dict[str, ImportOutcome]:
        """What an import would do with each draft. The caller holds the lock."""
        known = set(self._services) | set(drafts) | also_named
        plan: dict[str, ImportOutcome] = {}
        for name, draft in drafts.items():
            problems: list[str] = []
            if name in draft.depends_on:
                problems.append("a service cannot depend on itself")
            unknown = [d for d in draft.depends_on if d not in known]
            if unknown:
                problems.append(
                    "depends_on names a service that is neither registered nor in "
                    f"the file: {', '.join(unknown)}"
                )
            if problems:
                plan[name] = ImportOutcome(action="invalid", problems=problems)
                continue
            stored = self._services.get(name)
            if stored is None:
                plan[name] = ImportOutcome(action="create")
                continue
            wanted = draft.model_dump()
            changes = _draft_differences(stored, wanted)
            if not changes:
                action = "unchanged"
            elif on_conflict == "replace":
                action = "replace"
            elif on_conflict == "skip":
                action = "skip"
            else:
                action = "conflict"
            plan[name] = ImportOutcome(action=action, changes=changes)
        return plan

    def import_services(
        self,
        drafts: dict[str, ServiceDraft],
        on_conflict: str = "fail",
        apply: bool = False,
        also_named: set[str] | None = None,
    ) -> tuple[dict[str, ImportOutcome], bool]:
        """Plan an import of many services and, with ``apply``, write it.

        ``depends_on`` is checked against the registry **and** the batch, so
        the order of the entries does not matter and a cycle inside a file is
        legal, as it is in the registry. ``also_named`` holds names the file
        carries in entries the caller already refused: a dependency on one of
        them is not reported a second time as unknown.

        A name that is registered with the same fields is ``unchanged``. With
        other fields it is a ``conflict`` (``on_conflict`` "fail"), kept
        (``skip``) or overwritten like :meth:`update` does, builds and
        ``created_at`` kept (``replace``). An import never deletes a service.

        One ``conflict`` or ``invalid`` entry blocks the batch: nothing is
        written. Otherwise ``apply`` writes every ``create`` and ``replace``
        in one save. Returns the outcome by name and whether the batch was
        applied (true also when it held nothing to write)."""
        with self._lock:
            plan = self._plan_import(drafts, on_conflict, also_named or set())
            if not apply or any(o.action in BLOCKING_ACTIONS for o in plan.values()):
                return plan, False
            now = _now()
            fresh = dict(self._services)
            for name, outcome in plan.items():
                if outcome.action == "create":
                    fresh[name] = {
                        **drafts[name].model_dump(), "created_at": now, "updated_at": now,
                    }
                elif outcome.action == "replace":
                    fresh[name] = _overwritten(self._services[name], drafts[name], now)
            if any(o.action in ("create", "replace") for o in plan.values()):
                self._services = fresh
                self._save()
            return plan, True

    def set_build(
        self, name: str, environment: str, draft: BuildDraft, set_by: str
    ) -> ServiceBuild:
        """Declare the build of ``name`` deployed in ``environment``.

        The same ``version`` and ``source`` as stored writes nothing:
        ``set_by`` and ``set_at`` keep saying who declared this build first.
        ``KeyError`` when the service is not registered."""
        with self._lock:
            doc = self._services.get(name)
            if doc is None:
                raise KeyError(name)
            builds = dict(doc.get("builds") or {})
            stored = builds.get(environment)
            if (
                isinstance(stored, dict)
                and stored.get("version") == draft.version
                and (stored.get("source") or "") == draft.source
            ):
                return ServiceBuild(**stored)
            if environment not in builds and len(builds) >= MAX_BUILDS:
                raise TooManyBuilds(name)
            entry = {
                "version": draft.version,
                "source": draft.source,
                "set_by": set_by,
                "set_at": _now(),
            }
            builds[environment] = entry
            # a new dictionary, so a reader that holds the old document keeps it whole
            self._services[name] = {**doc, "builds": builds}
            self._save()
        return ServiceBuild(**entry)

    def delete_build(self, name: str, environment: str) -> bool:
        """Remove a declared build. ``False`` when none was stored for the
        environment; ``KeyError`` when the service is not registered."""
        with self._lock:
            doc = self._services.get(name)
            if doc is None:
                raise KeyError(name)
            builds = dict(doc.get("builds") or {})
            if environment not in builds:
                return False
            builds.pop(environment)
            fresh = {k: v for k, v in doc.items() if k != "builds"}
            if builds:
                fresh["builds"] = builds
            self._services[name] = fresh
            self._save()
        return True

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
