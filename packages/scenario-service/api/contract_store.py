"""The contracts of connections (ADR-0022, Decisions 33 and 40).

A *contract* is what an interface says it offers: for an ``http`` connection,
the operations of an OpenAPI 3 document. It hangs on the connection, keyed by
the connection's name, one contract a connection.

The store keeps what was read from the document (``contract_openapi``), not
the document: the operations, each with the action it proposes and a sample
payload, and the facts of the upload (title, version, hash, size, who, when).
Server hosts and security schemes are never kept and sample values under a
secret-named key are emptied before they reach this store. So it holds no
address and no secret: it does not encrypt and ``reencrypt_on_load`` does not
apply to it.

A contract is a reference. Nothing here is read when a run or Send builds a
step: what an ``http`` connection sends lives in the connection's own
``actions`` (Decision 32).

A contract outlives its connection (Decision 40): deleting a connection does
not delete it, so the assistant's journalled delete of a connection, reverted
from ``before``, has its contract again.

Stored as one JSON document (``CONTRACTS`` env var or ``contracts.json``
beside the other registries; ``:memory:`` in tests)::

    {"format": 1, "contracts": {connection: {kind, title, operations, ...}}}

``format`` is the shape version, with the rule of the service registry: a file
with a higher number, or one that is not valid JSON, is refused and never
overwritten.

Nothing seeds this store. It is empty on a fresh installation.
"""
from __future__ import annotations

import copy
import hashlib
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

FORMAT = 1


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _signature(operation: dict[str, Any]) -> str:
    """What makes two readings of one operation different for a caller."""
    return json.dumps(
        {k: operation.get(k) for k in ("action", "params", "body", "responses")},
        sort_keys=True, default=str,
    )


def changes(previous: dict[str, Any] | None, current: dict[str, Any]) -> dict[str, list[str]]:
    """The operation ids ``added``, ``removed`` and ``changed`` between two
    uploads. Everything is ``added`` on a first upload."""
    before = {o["id"]: o for o in (previous or {}).get("operations") or []}
    after = {o["id"]: o for o in current.get("operations") or []}
    return {
        "added": sorted(i for i in after if i not in before),
        "removed": sorted(i for i in before if i not in after),
        "changed": sorted(
            i for i in after if i in before and _signature(after[i]) != _signature(before[i])
        ),
    }


class ContractStore:
    def __init__(self, path: str | None = None) -> None:
        self._lock = threading.Lock()
        self._path: Path | None = (
            Path(path) if path and path not in (":memory:", "") else None
        )
        self._contracts: dict[str, dict[str, Any]] = {}
        #: Bumped on every write.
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
                f"contract registry file {self._path} cannot be read ({exc}). "
                "Repair it or move it away; it is not overwritten."
            ) from exc
        fmt = data.get("format", 1) if isinstance(data, dict) else None
        if not isinstance(data, dict) or not isinstance(fmt, int) or fmt > FORMAT:
            raise RuntimeError(
                f"contract registry file {self._path} has format {fmt!r}; this "
                f"release reads format {FORMAT} at most. It was written by a "
                "newer release and is not overwritten."
            )
        self._contracts = dict(data.get("contracts") or {})

    def _save(self) -> None:
        self.revision += 1
        if not self._path:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(json.dumps({"format": FORMAT, "contracts": self._contracts}))
        tmp.replace(self._path)

    # -- read ----------------------------------------------------------------

    def get(self, connection: str) -> dict[str, Any] | None:
        """The stored contract of a connection. The caller must not change
        it: it is the store's own object, handed out without a copy because
        the views read it on every request."""
        return self._contracts.get(connection)

    def connections(self) -> list[str]:
        return sorted(self._contracts)

    # -- write ---------------------------------------------------------------

    def put(
        self, connection: str, parsed: dict[str, Any], raw: bytes, *,
        file_name: str = "", uploaded_by: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Store what was read from an upload, replacing an earlier contract
        of the connection. Returns ``(stored, previous)``."""
        record = {
            **copy.deepcopy(parsed),
            "connection": connection,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size": len(raw),
            "file_name": file_name.strip()[:200],
            "uploaded_at": _now(),
            "uploaded_by": uploaded_by.strip()[:200],
        }
        with self._lock:
            previous = self._contracts.get(connection)
            self._contracts[connection] = record
            self._save()
        return record, previous

    def delete(self, connection: str) -> None:
        with self._lock:
            if self._contracts.pop(connection, None) is None:
                raise KeyError(connection)
            self._save()
