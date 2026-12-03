"""An in-process Schema Registry for the Avro codec tests (ADR-0016).

Serves the three read endpoints PayProbe uses through an ``httpx.MockTransport``
and counts calls, so tests can prove the cache and the single flight. Write
endpoints do not exist here, exactly as PayProbe never calls them.
"""

from __future__ import annotations

import json

import httpx

AUTH_SCHEMA = {
    "type": "record",
    "name": "Auth",
    "namespace": "pay",
    "fields": [
        {"name": "rrn", "type": "string"},
        {
            "name": "amount",
            "type": {"type": "bytes", "logicalType": "decimal", "precision": 12, "scale": 2},
        },
        {"name": "currency", "type": "string", "default": "EUR"},
        {"name": "ts", "type": {"type": "long", "logicalType": "timestamp-millis"}},
        {"name": "mcc", "type": ["null", "string"], "default": None},
    ],
}

DECISION_SCHEMA = {
    "type": "record",
    "name": "Decision",
    "namespace": "pay",
    "fields": [
        {"name": "rrn", "type": "string"},
        {
            "name": "decision",
            "type": {"type": "enum", "name": "Code", "symbols": ["APPROVE", "DECLINE", "REVIEW"]},
        },
    ],
}


class FakeRegistry:
    def __init__(self) -> None:
        self.subjects: dict[str, list[int]] = {}
        self.schemas: dict[int, dict] = {}
        self.calls: list[str] = []
        self.down = False
        self.last_headers: dict = {}
        self._next = 1

    def add(
        self,
        subject: str,
        schema: dict | str,
        *,
        schema_type: str | None = None,
        references: list | None = None,
    ) -> int:
        sid = self._next
        self._next += 1
        doc: dict = {"schema": schema if isinstance(schema, str) else json.dumps(schema)}
        if schema_type:
            doc["schemaType"] = schema_type
        if references:
            doc["references"] = references
        self.schemas[sid] = doc
        self.subjects.setdefault(subject, []).append(sid)
        return sid

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path)
        self.last_headers = dict(request.headers)
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        parts = [p for p in request.url.path.split("/") if p]
        if len(parts) == 3 and parts[:2] == ["schemas", "ids"]:
            doc = self.schemas.get(int(parts[2]))
            if doc is None:
                return httpx.Response(
                    404, json={"error_code": 40403, "message": "Schema not found"}
                )
            return httpx.Response(200, json=doc)
        if len(parts) == 4 and parts[0] == "subjects" and parts[2] == "versions":
            ids = self.subjects.get(parts[1])
            if not ids:
                return httpx.Response(
                    404, json={"error_code": 40401, "message": f"Subject '{parts[1]}' not found."}
                )
            version = len(ids) if parts[3] == "latest" else int(parts[3])
            sid = ids[version - 1]
            return httpx.Response(
                200, json={"subject": parts[1], "version": version, "id": sid, **self.schemas[sid]}
            )
        return httpx.Response(404, json={"message": "not found"})


def registry_config(url: str = "http://registry:8081", **extra) -> dict:
    return {"schema_registry": {"url": url, **extra}}
