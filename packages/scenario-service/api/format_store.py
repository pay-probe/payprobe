"""Persistence for the Message Format registry (versioned ISO specs).

Built-in seeds live in code (``BUILTIN_FORMATS``); user-created formats are kept
in a JSON document (``FORMATS_FILE``; ``:memory:`` keeps them in-process for
tests). Like the catalog store this is deliberately file-backed — low write,
single service, no schema migration.
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from models.message_format import BUILTIN_FORMATS, MessageFormat, MessageFormatDraft

from .crypto import is_secret_key

#: Marker of an export file. ``version`` grows when the file shape changes;
#: import reads every version up to its own and refuses a newer one.
EXPORT_KIND = "payprobe.message-formats"
EXPORT_VERSION = 1

#: Ids the routes ``/formats/export`` and ``/formats/import`` would shadow.
RESERVED_IDS = frozenset({"export", "import"})

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
_DRAFT_KEYS = ("protocol", "name", "version", "group", "description", "definition")


class FormatImportError(ValueError):
    """The file is not importable; nothing was written."""


class FormatImportConflict(Exception):
    """Ids in the file already exist and ``on_conflict`` is ``fail``."""

    def __init__(self, conflicts: list[dict], total: int) -> None:
        super().__init__("message formats already exist")
        self.conflicts = conflicts
        self.total = total


def _drop_clear_secrets(node: Any, parent: str | None = None) -> bool:
    """Remove every secret-named value that holds clear material from ``node``
    (in place) and say whether one was removed. The names are the platform's
    one secret-name list (``is_secret_key``: ``mac.key`` and the like). A
    ``${key.NAME}`` reference stays: it names a key and holds no material."""
    dropped = False
    if isinstance(node, dict):
        for name in list(node):
            value = node[name]
            if (isinstance(value, str) and value and not value.startswith("${")
                    and is_secret_key(str(name), parent)):
                del node[name]
                dropped = True
            elif _drop_clear_secrets(value, str(name)):
                dropped = True
    elif isinstance(node, list):
        for item in node:
            if _drop_clear_secrets(item, parent):
                dropped = True
    return dropped


def _mac_key_missing(definition: Any) -> bool:
    """A ``mac`` block without a key: the format cannot bind until one is set."""
    mac = definition.get("mac") if isinstance(definition, dict) else None
    return isinstance(mac, dict) and not mac.get("key")


def portable(fmt: MessageFormat) -> tuple[dict, bool]:
    """A format as an export entry, and whether key material was left out.

    Clear key material never leaves in a file: a ``mac.key`` written as hex is
    dropped and the entry keeps the ``mac`` block without it. A
    ``${key.NAME}`` reference is kept.
    """
    doc: dict = {"id": fmt.id, **{k: deepcopy(getattr(fmt, k)) for k in _DRAFT_KEYS}}
    return doc, _drop_clear_secrets(doc["definition"])


def export_document(formats: list[MessageFormat]) -> dict:
    entries, omitted = [], []
    for fmt in formats:
        doc, dropped = portable(fmt)
        entries.append(doc)
        if dropped:
            omitted.append(fmt.id)
    return {
        "kind": EXPORT_KIND,
        "version": EXPORT_VERSION,
        "formats": entries,
        "keys_omitted": omitted,
    }


def _entries(document: Any) -> list:
    """The format entries of an export file, or of one bare format object."""
    if not isinstance(document, dict):
        raise FormatImportError("document must be a JSON object")
    if "formats" not in document:
        if "protocol" in document:
            return [document]
        raise FormatImportError(
            f"not a message format export: expected kind '{EXPORT_KIND}' with a "
            "'formats' list, or one format object"
        )
    kind = document.get("kind", EXPORT_KIND)
    if kind != EXPORT_KIND:
        raise FormatImportError(f"kind is '{kind}', expected '{EXPORT_KIND}'")
    version = document.get("version", EXPORT_VERSION)
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise FormatImportError("version must be a positive integer")
    if version > EXPORT_VERSION:
        raise FormatImportError(
            f"file version {version} is newer than this server reads ({EXPORT_VERSION})"
        )
    entries = document["formats"]
    if not isinstance(entries, list):
        raise FormatImportError("'formats' must be a list")
    return entries


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or uuid.uuid4().hex[:8]


class FormatStore:
    def __init__(self, path: str | None = None) -> None:
        self._lock = threading.Lock()
        self._path: Path | None = (
            Path(path) if path and path not in (":memory:", "") else None
        )
        self._custom: dict[str, dict] = {}
        self._load()

    # -- persistence ---------------------------------------------------------

    def _load(self) -> None:
        if self._path and self._path.is_file():
            try:
                self._custom = dict(json.loads(self._path.read_text()).get("formats") or {})
            except (json.JSONDecodeError, OSError):
                self._custom = {}

    def _save(self) -> None:
        if not self._path:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(json.dumps({"formats": self._custom}, indent=2))
        tmp.replace(self._path)

    # -- read ----------------------------------------------------------------

    def list(self, protocol: str | None = None) -> list[MessageFormat]:
        builtin_ids = {f.id for f in BUILTIN_FORMATS}
        out: list[MessageFormat] = []
        for f in BUILTIN_FORMATS:
            if f.id in self._custom:  # an override of a builtin id
                out.append(MessageFormat(**{**self._custom[f.id], "id": f.id}))
            else:
                out.append(f)
        for fid, doc in self._custom.items():
            if fid not in builtin_ids:
                out.append(MessageFormat(**{**doc, "id": fid}))
        if protocol:
            out = [f for f in out if f.protocol == protocol]
        return out

    def get(self, fid: str) -> MessageFormat | None:
        return next((f for f in self.list() if f.id == fid), None)

    # -- write ---------------------------------------------------------------

    def _unique_id(self, base: str) -> str:
        return self._free_id(base, {f.id for f in self.list()})

    @staticmethod
    def _free_id(base: str, taken: set[str]) -> str:
        fid, n = base, 2
        while fid in taken or fid in RESERVED_IDS:
            fid = f"{base}-{n}"; n += 1
        return fid

    def create(self, draft: MessageFormatDraft, fid: str | None = None) -> MessageFormat:
        new_id = fid or self._unique_id(_slug(f"{draft.name}-{draft.version}"))
        doc = draft.model_dump()
        doc["builtin"] = False
        doc["updated_at"] = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._custom[new_id] = doc
            self._save()
        return MessageFormat(**{**doc, "id": new_id})

    def update(self, fid: str, draft: MessageFormatDraft) -> MessageFormat:
        doc = draft.model_dump()
        doc["builtin"] = False
        doc["updated_at"] = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._custom[fid] = doc
            self._save()
        return MessageFormat(**{**doc, "id": fid})

    def clone(self, fid: str, name: str | None, version: str | None) -> MessageFormat:
        src = self.get(fid)
        if src is None:
            raise KeyError(fid)
        draft = MessageFormatDraft(
            protocol=src.protocol,
            name=name or f"{src.name} (copy)",
            version=version or "1",
            group=src.group,
            description=src.description,
            definition=src.definition,
        )
        return self.create(draft)

    def delete(self, fid: str) -> None:
        if fid in {f.id for f in BUILTIN_FORMATS} and fid not in self._custom:
            raise ValueError("built-in formats cannot be deleted — clone instead")
        with self._lock:
            if self._custom.pop(fid, None) is None:
                raise KeyError(fid)
            self._save()

    # -- import / export -----------------------------------------------------

    def custom(self) -> list[MessageFormat]:
        """Every format an operator created (what "export all" ships)."""
        return [f for f in self.list() if not f.builtin]

    def import_document(self, document: Any, on_conflict: str = "fail") -> dict:
        """Create the formats of an export file. All or nothing.

        An entry keeps its ``id``, because connections, simulators and steps
        refer to a format by id; an entry without one gets a fresh id from its
        name and version. An id that already exists is a conflict: ``fail``
        refuses the whole file, ``replace`` overwrites the stored format,
        ``skip`` leaves it. A built-in id is never written, under any mode.
        ``keys_missing`` lists the written formats that came without their key
        material: the file's ``keys_omitted``, and any ``mac`` block with no key.
        """
        if on_conflict not in ("fail", "replace", "skip"):
            raise FormatImportError("on_conflict must be fail, replace or skip")
        entries = _entries(document)
        if not entries:
            raise FormatImportError("the file holds no formats")
        # ids the exporting side says it stripped key material from
        omitted = document.get("keys_omitted") if "formats" in document else None
        omitted = {x for x in omitted if isinstance(x, str)} if isinstance(omitted, list) else set()

        # 1. validate every entry before anything is written
        parsed: list[tuple[str | None, MessageFormatDraft]] = []
        seen: set[str] = set()
        for i, entry in enumerate(entries):
            label = f"formats[{i}]"
            if not isinstance(entry, dict):
                raise FormatImportError(f"{label}: must be an object")
            if entry.get("name"):
                label += f" ({entry['name']})"
            fid = entry.get("id")
            if fid is not None:
                if not isinstance(fid, str) or not _ID_RE.match(fid) or fid in RESERVED_IDS:
                    raise FormatImportError(
                        f"{label}: id must be 1 to 120 letters, digits, '.', '_' or '-' "
                        "and not 'export' or 'import'"
                    )
                if fid in seen:
                    raise FormatImportError(f"{label}: id '{fid}' appears twice in the file")
                seen.add(fid)
            try:
                draft = MessageFormatDraft(**{k: entry[k] for k in _DRAFT_KEYS if k in entry})
            except ValueError as exc:
                raise FormatImportError(f"{label}: {exc}") from None
            parsed.append((fid, draft))

        builtin_ids = {f.id for f in BUILTIN_FORMATS}
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            # 2. plan against the registry as it is now
            taken = {f.id for f in self.list()}
            clashes = [(fid, d) for fid, d in parsed if fid in taken]
            if clashes and on_conflict == "fail":
                raise FormatImportConflict(
                    [{"id": fid, "name": d.name, "builtin": fid in builtin_ids}
                     for fid, d in clashes],
                    total=len(parsed),
                )
            result: dict = {"created": [], "replaced": [], "skipped": [], "keys_missing": []}
            writes: dict[str, dict] = {}
            for fid, draft in parsed:
                if fid is None:
                    fid = self._free_id(_slug(f"{draft.name}-{draft.version}"), taken)
                    action = "created"
                elif fid not in taken:
                    action = "created"
                elif fid in builtin_ids or on_conflict == "skip":
                    result["skipped"].append(fid)
                    continue
                else:
                    action = "replaced"
                taken.add(fid)
                writes[fid] = {**draft.model_dump(), "builtin": False, "updated_at": now}
                result[action].append(fid)
                if fid in omitted or _mac_key_missing(draft.definition):
                    result["keys_missing"].append(fid)
            # 3. one write
            if writes:
                self._custom.update(writes)
                self._save()
        return result
