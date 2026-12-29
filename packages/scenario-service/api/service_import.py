"""Many services in one file (ADR-0022 phase 6, Decisions 51 to 57).

A file registers services in bulk: an installation with two hundred systems
is not typed in one form at a time. The same file is what
``GET /export/services`` writes, so "export, edit, import" changes many
records at once and moves a registry to another installation.

The file::

    {"kind": "payprobe.services", "version": 1,
     "services": [{"name": "card-switch", "title": "...", "owner": "...", ...}]}

An entry is the body of ``POST /services``: the name and the editable
fields, validated by the same model (:class:`ServiceCreate`). The file holds
nothing else. No build (a build is declared per environment by the build
routes, Decision 42), no membership (that is a field on the connection,
Decision 6), no address and no secret (Decision 3).

The body of the request **is** the file. Nothing is fetched: a link in an
entry is text.

One function, :func:`run_import`, plans and applies. A dry run and the write
therefore cannot disagree about what an entry means, and the write plans
again under the store's lock.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, ValidationError

from .service_store import (
    BLOCKING_ACTIONS,
    NAME_RE,
    ImportAction,
    OnConflict,
    Service,
    ServiceCreate,
    ServiceDraft,
    ServiceStore,
)

KIND = "payprobe.services"
VERSION = 1
#: Entries a file may hold. The request size limit (``MAX_BODY_BYTES``, 1 MiB)
#: is reached first by a file whose entries are long.
MAX_ENTRIES = 500

_FILE_KEYS = ("kind", "version", "services")

#: Keys a person copies from another answer of the API into an entry, with
#: where each one belongs.
_FOREIGN_KEYS = {
    "builds": "a build is declared per environment with "
              "PUT /services/{name}/builds/{environment}; a file does not carry it",
    "connections": "membership is the field 'service' on a connection; a file does not set it",
    "interfaces": "interfaces are derived from the connections that name the service",
    "scenarios": "the scenarios that cover a service are derived, never stored",
    "created_at": "the registry sets it",
    "updated_at": "the registry sets it",
}


class ImportFileError(ValueError):
    """The body is not a services file at all (as opposed to a file with a
    bad entry, which the plan reports entry by entry)."""


class ImportProblem(BaseModel):
    #: The key of the entry the problem is in, dotted (``links.0.url``);
    #: empty when it concerns the entry as a whole.
    field: str = ""
    message: str


class ImportEntry(BaseModel):
    #: Position in the file's ``services`` list, from 0.
    index: int
    name: str
    action: ImportAction
    #: For a name that is registered: the fields the file would change.
    changes: list[str] = Field(default_factory=list)
    problems: list[ImportProblem] = Field(default_factory=list)


class ImportResult(BaseModel):
    """The plan of an import and, when ``applied``, what was written."""

    #: True when the registry now holds what the file says. False for a dry
    #: run and for a batch that an entry blocked.
    applied: bool
    dry_run: bool
    on_conflict: OnConflict
    total: int
    #: Entries per action; every action is a key.
    counts: dict[str, int]
    #: Entries that stop the whole batch (``conflict`` + ``invalid``).
    blocked: int
    entries: list[ImportEntry]


def export_document(services: list[Service]) -> dict[str, Any]:
    """The file for ``services``: name and editable fields, by name."""
    fields = list(ServiceDraft.model_fields)
    return {
        "kind": KIND,
        "version": VERSION,
        "services": [
            {"name": svc.name, **svc.model_dump(include=set(fields))}
            for svc in sorted(services, key=lambda s: s.name)
        ],
    }


def read_entries(document: Any) -> list[Any]:
    """The raw entries of a file, or :class:`ImportFileError`."""
    if not isinstance(document, dict):
        raise ImportFileError(
            f'the file is a JSON object {{"kind": "{KIND}", "version": {VERSION}, '
            '"services": [...]}'
        )
    extra = sorted(k for k in document if k not in _FILE_KEYS)
    if extra:
        raise ImportFileError(
            f"the file has keys it may not hold: {', '.join(str(k)[:40] for k in extra[:10])}. "
            f"It holds {', '.join(_FILE_KEYS)}"
        )
    if document.get("kind") != KIND:
        raise ImportFileError(f'"kind" must be "{KIND}"')
    version = document.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ImportFileError('"version" must be a whole number, 1 or more')
    if version > VERSION:
        raise ImportFileError(
            f"the file has version {version}; this release reads version {VERSION} at "
            "most. It was written by a newer release"
        )
    entries = document.get("services")
    if not isinstance(entries, list):
        raise ImportFileError('"services" must be a list')
    if len(entries) > MAX_ENTRIES:
        raise ImportFileError(
            f"the file holds {len(entries)} services; one import takes {MAX_ENTRIES} at most"
        )
    return entries


def _shown_name(entry: Any) -> str:
    """The name to report an entry by. It is the caller's own text, cut short
    so a wrong file cannot fill the answer."""
    name = entry.get("name") if isinstance(entry, dict) else None
    return name[:80] if isinstance(name, str) else ""


def _entry_problems(exc: ValidationError) -> list[ImportProblem]:
    """The model's errors without the offending input: a refused link may be
    refused because it carries a password."""
    out: list[ImportProblem] = []
    for err in exc.errors(include_url=False, include_input=False, include_context=False):
        field = ".".join(str(part) for part in err.get("loc", ()))
        message = str(err.get("msg", "invalid")).removeprefix("Value error, ")
        if err.get("type") == "extra_forbidden":
            message = _FOREIGN_KEYS.get(field, "not a field of a service")
        out.append(ImportProblem(field=field[:120], message=message))
    return out


def run_import(
    store: ServiceStore, document: Any, on_conflict: OnConflict = "fail", apply: bool = False,
) -> ImportResult:
    """Plan the import of a file and, with ``apply``, write it.

    Every entry gets one action. ``invalid`` (the entry breaks a rule of a
    service record, names a dependency nobody holds, or shares its name with
    another entry) and ``conflict`` (the name is registered with other fields
    and ``on_conflict`` is "fail") block the batch: nothing is written."""
    raw = read_entries(document)
    entries: list[ImportEntry | None] = [None] * len(raw)
    drafts: dict[str, ServiceDraft] = {}
    index_of: dict[str, int] = {}

    # the same name twice: neither entry is the one the caller meant
    seen: dict[str, list[int]] = {}
    for i, entry in enumerate(raw):
        name = entry.get("name") if isinstance(entry, dict) else None
        if isinstance(name, str) and NAME_RE.match(name):
            seen.setdefault(name, []).append(i)
    twice = {name: at for name, at in seen.items() if len(at) > 1}

    for i, entry in enumerate(raw):
        shown = _shown_name(entry)
        if not isinstance(entry, dict):
            entries[i] = ImportEntry(index=i, name="", action="invalid", problems=[
                ImportProblem(message="an entry is a JSON object with a name"),
            ])
            continue
        try:
            body = ServiceCreate(**entry)
        except ValidationError as exc:
            entries[i] = ImportEntry(
                index=i, name=shown, action="invalid", problems=_entry_problems(exc))
            continue
        if body.name in twice:
            where = ", ".join(f"services[{n}]" for n in twice[body.name])
            entries[i] = ImportEntry(index=i, name=body.name, action="invalid", problems=[
                ImportProblem(
                    field="name", message=f"the name is in the file more than once ({where})"),
            ])
            continue
        drafts[body.name] = ServiceDraft(**body.model_dump(exclude={"name"}))
        index_of[body.name] = i

    refused = set(seen) - set(drafts)
    blocked_already = any(e is not None for e in entries)
    plan, applied = store.import_services(
        drafts, on_conflict, apply and not blocked_already, also_named=refused)
    for name, outcome in plan.items():
        i = index_of[name]
        entries[i] = ImportEntry(
            index=i, name=name, action=outcome.action, changes=outcome.changes,
            problems=[ImportProblem(field="depends_on", message=m) for m in outcome.problems],
        )

    done = [e for e in entries if e is not None]
    counts = {action: 0 for action in ImportAction.__args__}  # type: ignore[attr-defined]
    for e in done:
        counts[e.action] += 1
    return ImportResult(
        applied=applied,
        dry_run=not apply,
        on_conflict=on_conflict,
        total=len(done),
        counts=counts,
        blocked=sum(counts[a] for a in BLOCKING_ACTIONS),
        entries=done,
    )
