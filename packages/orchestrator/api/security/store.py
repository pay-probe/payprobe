"""Storage of the security module (ADR-0021 Decisions 2, 7, 8 and 21).

One SQLite file, ``SECURITY_DB``, with three tables:

* ``security_records``  authorisation records. A draft becomes approved once
  and is then immutable; a trigger refuses any later change of its content.
* ``security_runs``     one row per security run: its kind, its record, who
  started it, how it ended.
* ``security_audit``    append-only. Every row holds the hash of the row
  before it. There is no method here that changes or removes a row, and
  triggers refuse both in SQL.

Two pieces of state are *derived from the audit* and have no table:

* the stop latch: the last ``stop_all`` or ``resume`` row;
* the class of an environment: the last ``class_changed`` row for it.

So neither can change without an audit row, and a state change and its row
are one transaction.

Every write runs under a lock inside ``BEGIN IMMEDIATE``: the next ``seq``
and ``prev_hash`` are read and written in one step, also when two
orchestrator replicas share the file.

Limit: the chain shows a row that was changed, removed from the middle or
inserted. It cannot show that the newest rows were cut off, or that the whole
file was replaced by an older copy. Keep the head hash that
``GET /security/audit/verify`` returns somewhere else to notice that.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from payprobe_common.security_scope import canonical

CLASSES = ("test", "production")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS security_records (
    id           TEXT PRIMARY KEY,
    status       TEXT NOT NULL,
    doc          TEXT NOT NULL,
    content_hash TEXT,
    revoked_by   TEXT,
    revoked_at   TEXT
);
CREATE TABLE IF NOT EXISTS security_runs (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    record_id   TEXT NOT NULL,
    record_hash TEXT NOT NULL,
    environment TEXT NOT NULL,
    started_by  TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    status      TEXT NOT NULL,
    ended_at    TEXT,
    stop_reason TEXT,
    scope_hash  TEXT NOT NULL,
    detail      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS security_audit (
    seq         INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL,
    actor       TEXT NOT NULL,
    roles       TEXT NOT NULL,
    action      TEXT NOT NULL,
    object      TEXT NOT NULL,
    object_hash TEXT NOT NULL,
    detail      TEXT NOT NULL,
    prev_hash   TEXT NOT NULL,
    row_hash    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS security_audit_action ON security_audit (action, object, seq);
CREATE TRIGGER IF NOT EXISTS security_audit_no_update BEFORE UPDATE ON security_audit
BEGIN SELECT RAISE(ABORT, 'the security audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS security_audit_no_delete BEFORE DELETE ON security_audit
BEGIN SELECT RAISE(ABORT, 'the security audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS security_records_frozen
BEFORE UPDATE OF doc, content_hash ON security_records WHEN OLD.status != 'draft'
BEGIN SELECT RAISE(ABORT, 'an approved or revoked record is immutable'); END;
CREATE TRIGGER IF NOT EXISTS security_records_status
BEFORE UPDATE OF status ON security_records
WHEN OLD.status = 'revoked' OR (OLD.status = 'approved' AND NEW.status != 'revoked')
BEGIN SELECT RAISE(ABORT, 'a record only moves from draft to approved to revoked'); END;
CREATE TRIGGER IF NOT EXISTS security_records_no_delete BEFORE DELETE ON security_records
BEGIN SELECT RAISE(ABORT, 'authorisation records are never deleted'); END;
"""


class StoreError(Exception):
    """A refusal with the HTTP status the route should answer."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _row_hash(row: dict) -> str:
    body = {k: row[k] for k in (
        "seq", "ts", "actor", "roles", "action", "object", "object_hash", "detail", "prev_hash")}
    return hashlib.sha256(canonical(body)).hexdigest()


def _sub(actor: dict | None) -> str:
    return str((actor or {}).get("sub") or "")


class SecurityStore:
    def __init__(self, path: str = ":memory:") -> None:
        self.path = path or ":memory:"
        self.persistent = self.path != ":memory:"
        self._lock = threading.RLock()
        # isolation_level=None: transactions are opened and closed here, by hand
        self._db = sqlite3.connect(
            self.path, check_same_thread=False, isolation_level=None, timeout=15
        )
        self._db.row_factory = sqlite3.Row
        if self.persistent:
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)

    @contextlib.contextmanager
    def _tx(self):
        """One write transaction: the lock, then ``BEGIN IMMEDIATE`` so no
        other connection writes between our read of the chain head and our
        insert."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            else:
                self._db.execute("COMMIT")

    # -- audit ------------------------------------------------------------------

    def _append(
        self,
        actor: dict | None,
        action: str,
        obj: str,
        object_hash: str = "",
        detail: dict | None = None,
        untrusted: str | None = None,
    ) -> dict:
        """Insert the next row of the chain. Call inside ``_tx`` only."""
        detail = dict(detail or {})
        if (actor or {}).get("dev") or untrusted:
            # identities on this installation prove nothing (ADR-0021 Decision 6)
            detail["dev"] = True
        if untrusted:
            detail["untrusted"] = untrusted
        last = self._db.execute(
            "SELECT seq, row_hash FROM security_audit ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        row = {
            "seq": (last["seq"] + 1) if last else 1,
            "ts": now_iso(),
            "actor": _sub(actor) or "unknown",
            "roles": sorted(str(r) for r in ((actor or {}).get("roles") or [])),
            "action": action,
            "object": obj,
            "object_hash": object_hash or "",
            "detail": detail,
            "prev_hash": last["row_hash"] if last else "",
        }
        row["row_hash"] = _row_hash(row)
        self._db.execute(
            "INSERT INTO security_audit (seq, ts, actor, roles, action, object, object_hash,"
            " detail, prev_hash, row_hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (row["seq"], row["ts"], row["actor"], json.dumps(row["roles"]), action, obj,
             row["object_hash"], json.dumps(detail, sort_keys=True), row["prev_hash"],
             row["row_hash"]),
        )
        return row

    def audit(
        self,
        actor: dict | None,
        action: str,
        obj: str,
        object_hash: str = "",
        detail: dict | None = None,
        untrusted: str | None = None,
    ) -> dict:
        with self._tx():
            return self._append(actor, action, obj, object_hash, detail, untrusted)

    @staticmethod
    def _audit_row(r: sqlite3.Row) -> dict:
        return {
            "seq": r["seq"], "ts": r["ts"], "actor": r["actor"],
            "roles": json.loads(r["roles"]), "action": r["action"], "object": r["object"],
            "object_hash": r["object_hash"], "detail": json.loads(r["detail"]),
            "prev_hash": r["prev_hash"], "row_hash": r["row_hash"],
        }

    def audit_rows(self, limit: int = 100, before: int | None = None) -> list[dict]:
        """Rows newest first. ``before`` pages back from a ``seq``."""
        limit = max(1, min(int(limit), 500))
        with self._lock:
            if before is None:
                rows = self._db.execute(
                    "SELECT * FROM security_audit ORDER BY seq DESC LIMIT ?", (limit,))
            else:
                rows = self._db.execute(
                    "SELECT * FROM security_audit WHERE seq < ? ORDER BY seq DESC LIMIT ?",
                    (int(before), limit))
            return [self._audit_row(r) for r in rows.fetchall()]

    def verify(self) -> dict:
        """Walk the whole chain. ``ok`` is False at the first row whose number,
        link or hash is wrong."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM security_audit ORDER BY seq").fetchall()
        prev, expected = "", 1
        for r in rows:
            row = self._audit_row(r)
            problem = None
            if row["seq"] != expected:
                problem = f"row {expected} is missing"
            elif row["prev_hash"] != prev:
                problem = "the link to the row before it does not match"
            elif _row_hash(row) != row["row_hash"]:
                problem = "the row does not match its hash"
            if problem:
                return {"ok": False, "rows": len(rows), "broken_at": row["seq"],
                        "reason": problem}
            prev, expected = row["row_hash"], expected + 1
        return {"ok": True, "rows": len(rows), "head": prev}

    def _last(self, actions: tuple[str, ...], obj: str | None = None) -> dict | None:
        marks = ",".join("?" for _ in actions)
        sql = f"SELECT * FROM security_audit WHERE action IN ({marks})"
        args: list[Any] = list(actions)
        if obj is not None:
            sql += " AND object = ?"
            args.append(obj)
        r = self._db.execute(sql + " ORDER BY seq DESC LIMIT 1", args).fetchone()
        return self._audit_row(r) if r else None

    # -- the stop latch ----------------------------------------------------------

    def stopped(self) -> dict | None:
        """The stop-all that is still in force, or None."""
        with self._lock:
            row = self._last(("stop_all", "resume"))
        if row is None or row["action"] != "stop_all":
            return None
        return {"by": row["actor"], "at": row["ts"], "seq": row["seq"]}

    def stop_all(self, actor: dict | None, untrusted: str | None = None) -> list[dict]:
        """Set the latch, mark every running security run as stopped, and
        return those runs so the caller can cancel them. The latch row is
        written first: a start that comes later is refused by ``add_run``."""
        with self._tx():
            running = self._runs("WHERE status = 'running'")
            self._append(actor, "stop_all", "security", "",
                         {"runs": [r["id"] for r in running]}, untrusted)
            self._db.execute(
                "UPDATE security_runs SET status = 'stopped', stop_reason = 'stop_all',"
                " ended_at = ? WHERE status = 'running'", (now_iso(),))
        return running

    def resume(self, actor: dict | None, untrusted: str | None = None) -> None:
        with self._tx():
            row = self._last(("stop_all", "resume"))
            if row is None or row["action"] != "stop_all":
                raise StoreError(409, "security runs are not stopped")
            self._append(actor, "resume", "security", "", {"stop_seq": row["seq"]}, untrusted)

    # -- the class of an environment ------------------------------------------------

    def environment_class(self, name: str) -> dict | None:
        """The last class change recorded for an environment name, with the
        registry identity it was made for. The caller compares that identity
        with the registry's: a record made again under the same name has no
        class."""
        with self._lock:
            row = self._last(("class_changed",), f"environment:{name}")
        if row is None:
            return None
        return {
            "classification": row["detail"].get("classification"),
            "registry_uid": row["detail"].get("registry_uid"),
            "by": row["actor"], "at": row["ts"], "seq": row["seq"],
        }

    def set_environment_class(
        self,
        name: str,
        classification: str | None,
        registry_uid: str,
        actor: dict | None,
        untrusted: str | None = None,
        reason: str = "",
    ) -> dict:
        if classification is not None and classification not in CLASSES:
            raise StoreError(400, "classification must be 'test', 'production' or null")
        with self._tx():
            before = self._last(("class_changed",), f"environment:{name}")
            self._append(
                actor, "class_changed", f"environment:{name}", "",
                {"classification": classification, "registry_uid": registry_uid,
                 "was": (before or {}).get("detail", {}).get("classification"),
                 "reason": reason},
                untrusted,
            )
        return self.environment_class(name) or {}

    # -- records ----------------------------------------------------------------

    @staticmethod
    def _record(r: sqlite3.Row) -> dict:
        doc = json.loads(r["doc"])
        doc.setdefault("approved_by", None)
        doc.setdefault("approved_at", None)
        return {**doc, "status": r["status"], "content_hash": r["content_hash"],
                "revoked_by": r["revoked_by"], "revoked_at": r["revoked_at"]}

    @staticmethod
    def hashed_part(record: dict) -> dict:
        """What ``content_hash`` covers: everything except the status, the
        hash itself and the revocation."""
        return {k: v for k, v in record.items()
                if k not in ("status", "content_hash", "revoked_by", "revoked_at")}

    def record_hash_ok(self, record: dict) -> bool:
        if not record.get("content_hash"):
            return False
        return hashlib.sha256(canonical(self.hashed_part(record))).hexdigest() == \
            record["content_hash"]

    def get_record(self, rid: str) -> dict | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM security_records WHERE id = ?", (rid,)).fetchone()
        return self._record(r) if r else None

    def list_records(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM security_records").fetchall()
        out = [self._record(r) for r in rows]
        return sorted(out, key=lambda r: r.get("created_at") or "", reverse=True)

    def create_record(self, doc: dict, actor: dict | None, untrusted: str | None = None) -> dict:
        rid = uuid.uuid4().hex[:12]
        stored = {**doc, "id": rid, "created_by": _sub(actor), "created_at": now_iso()}
        with self._tx():
            self._db.execute(
                "INSERT INTO security_records (id, status, doc) VALUES (?, 'draft', ?)",
                (rid, json.dumps(stored, sort_keys=True)))
            self._append(actor, "record_created", f"record:{rid}", "",
                         {"name": doc.get("name"), "environment": doc.get("environment")},
                         untrusted)
        return self.get_record(rid) or {}

    def approve_record(
        self,
        rid: str,
        frozen: dict,
        actor: dict | None,
        detail: dict | None = None,
        untrusted: str | None = None,
    ) -> dict:
        """Freeze a draft as approved. ``frozen`` is the content the approver
        saw, with the addresses each target resolved to. Its hash is stored
        and written to the audit in the same transaction."""
        with self._tx():
            r = self._db.execute("SELECT * FROM security_records WHERE id = ?", (rid,)).fetchone()
            if r is None:
                raise StoreError(404, f"no authorisation record '{rid}'")
            if r["status"] != "draft":
                raise StoreError(409, f"record '{rid}' is {r['status']}, not a draft")
            current = json.loads(r["doc"])
            stored = {
                **frozen,
                "id": rid,
                "created_by": current["created_by"],
                "created_at": current["created_at"],
                "approved_by": _sub(actor),
                "approved_at": now_iso(),
            }
            digest = hashlib.sha256(canonical(stored)).hexdigest()
            self._db.execute(
                "UPDATE security_records SET status = 'approved', doc = ?, content_hash = ?"
                " WHERE id = ?", (json.dumps(stored, sort_keys=True), digest, rid))
            self._append(actor, "record_approved", f"record:{rid}", digest,
                         {"environment": stored.get("environment"),
                          "targets": len(stored.get("targets") or []), **(detail or {})},
                         untrusted)
        return self.get_record(rid) or {}

    def revoke_record(self, rid: str, actor: dict | None, untrusted: str | None = None) -> dict:
        with self._tx():
            r = self._db.execute("SELECT * FROM security_records WHERE id = ?", (rid,)).fetchone()
            if r is None:
                raise StoreError(404, f"no authorisation record '{rid}'")
            if r["status"] == "revoked":
                raise StoreError(409, f"record '{rid}' is already revoked")
            self._db.execute(
                "UPDATE security_records SET status = 'revoked', revoked_by = ?, revoked_at = ?"
                " WHERE id = ?", (_sub(actor), now_iso(), rid))
            self._append(actor, "record_revoked", f"record:{rid}", r["content_hash"] or "",
                         {"was": r["status"]}, untrusted)
        return self.get_record(rid) or {}

    # -- runs -------------------------------------------------------------------

    @staticmethod
    def _run(r: sqlite3.Row) -> dict:
        return {
            "id": r["id"], "kind": r["kind"], "record_id": r["record_id"],
            "record_hash": r["record_hash"], "environment": r["environment"],
            "started_by": r["started_by"], "started_at": r["started_at"],
            "status": r["status"], "ended_at": r["ended_at"], "stop_reason": r["stop_reason"],
            "scope_hash": r["scope_hash"], "detail": json.loads(r["detail"]),
        }

    def _runs(self, where: str = "", args: tuple = ()) -> list[dict]:
        rows = self._db.execute(
            f"SELECT * FROM security_runs {where} ORDER BY started_at DESC", args).fetchall()
        return [self._run(r) for r in rows]

    def list_runs(self, limit: int = 200) -> list[dict]:
        with self._lock:
            return self._runs()[: max(1, min(int(limit), 1000))]

    def running_runs(self) -> list[dict]:
        with self._lock:
            return self._runs("WHERE status = 'running'")

    def get_run(self, run_id: str) -> dict | None:
        with self._lock:
            found = self._runs("WHERE id = ?", (run_id,))
        return found[0] if found else None

    def add_run(
        self,
        run_id: str,
        kind: str,
        record: dict,
        actor: dict | None,
        *,
        scope_hash: str,
        detail: dict | None = None,
        untrusted: str | None = None,
    ) -> dict:
        """Record a run that is about to start. The stop latch, the state of
        the record and the class of its environment are read in the same
        transaction as the insert: after a stop-all, a revoke or a change of
        class nothing is recorded and nothing starts."""
        with self._tx():
            latch = self._last(("stop_all", "resume"))
            if latch is not None and latch["action"] == "stop_all":
                raise StoreError(
                    409,
                    f"security runs were stopped by {latch['actor']} at {latch['ts']}. "
                    "A security role holder has to resume them first",
                )
            # the caller read the record and the class some awaits ago: a
            # revoke or a new class in between must still win
            row = self._db.execute(
                "SELECT status, content_hash FROM security_records WHERE id = ?",
                (record["id"],)).fetchone()
            if row is None or row["status"] != "approved" \
                    or row["content_hash"] != record.get("content_hash"):
                state = row["status"] if row is not None else "gone"
                raise StoreError(
                    403,
                    f"authorisation record '{record['id']}' is {state} now. "
                    "Nothing was started",
                )
            env = str(record.get("environment") or "")
            cls = self._last(("class_changed",), f"environment:{env}")
            if cls is None or cls["detail"].get("classification") != "test" \
                    or cls["detail"].get("registry_uid") != record.get("environment_uid"):
                raise StoreError(
                    403,
                    f"environment '{env}' is not classified test for this record now. "
                    "Nothing was started",
                )
            self._db.execute(
                "INSERT INTO security_runs (id, kind, record_id, record_hash, environment,"
                " started_by, started_at, status, scope_hash, detail)"
                " VALUES (?,?,?,?,?,?,?, 'running', ?, ?)",
                (run_id, kind, record["id"], record.get("content_hash") or "",
                 str(record.get("environment") or ""), _sub(actor), now_iso(), scope_hash,
                 json.dumps(detail or {}, sort_keys=True)))
            self._append(actor, "run_started", f"run:{run_id}", scope_hash,
                         {"kind": kind, "record_id": record["id"], **(detail or {})}, untrusted)
        return self.get_run(run_id) or {}

    def finish_run(self, run_id: str, status: str, reason: str | None = None) -> None:
        """The run ended by itself. A run that was already stopped keeps that
        state. A run its own fence stopped (``status == 'stopped'``) is
        audited: nobody pressed a button, but something was refused."""
        with self._tx():
            cur = self._db.execute(
                "UPDATE security_runs SET status = ?, stop_reason = ?, ended_at = ?"
                " WHERE id = ? AND status = 'running'", (status, reason, now_iso(), run_id))
            if cur.rowcount and status == "stopped":
                self._append({"sub": "system"}, "run_stopped", f"run:{run_id}", "",
                             {"reason": reason or ""})

    def stop_run(
        self, run_id: str, actor: dict | None, reason: str = "stopped_by_user",
        untrusted: str | None = None,
    ) -> dict:
        with self._tx():
            r = self._db.execute("SELECT * FROM security_runs WHERE id = ?", (run_id,)).fetchone()
            if r is None:
                raise StoreError(404, f"no security run '{run_id}'")
            if r["status"] == "running":
                self._db.execute(
                    "UPDATE security_runs SET status = 'stopped', stop_reason = ?, ended_at = ?"
                    " WHERE id = ?", (reason, now_iso(), run_id))
                self._append(actor, "run_stopped", f"run:{run_id}", "", {"reason": reason},
                             untrusted)
        return self.get_run(run_id) or {}
