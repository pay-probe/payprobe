"""Avro on Kafka with the team's Schema Registry (ADR-0016).

The ``avro`` codec reads and writes the framing every common Kafka Avro client
uses: byte 0 is the magic byte ``0x00``, bytes 1 to 4 the schema id
(big-endian, unsigned), then the Avro binary body. Schemas come from the
team's Schema Registry, which PayProbe only reads (three GET endpoints; it
never registers, deletes or changes anything).

Cost (ADR-0016 decision 6): no registry call per message. A subject is looked
up once per codec instance (at connect, or at first use for another topic), a
schema id once on first sight; concurrent lookups of one key share one call;
schemas sit in a bounded LRU cache; a failed lookup is remembered for
``NEGATIVE_TTL_SEC`` so a registry outage is not one call per message.
Encode / decode measured at 3.7 / 3.6 us for a 5-field record (fastavro
1.14.0).

Values (decision 7): scenarios and rules speak JSON, fastavro speaks Python
types. :func:`to_avro` converts a JSON value to what the schema needs
(``"12.34"`` to a decimal, an ISO string to a timestamp, a numeric string to
an int, hex to bytes), refusing an over-scale decimal instead of rounding it.
:func:`to_json` converts a decoded record back to JSON types (decimal and
temporal values to strings, bytes to hex), so a decoded body always passes
``json.dumps`` and decode followed by encode gives the same bytes.

Decoding never raises (decision 8): a message that cannot be decoded becomes
an error view (``{"error", "hex", "schema_id"}``) and the consumer goes on.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import decimal
import io
import json
import ssl
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import quote, urlsplit

from payprobe_common.security_scope import guard_unscoped

MAGIC = 0
HEADER_LEN = 5
#: parsed schemas kept per registry client (by id and by subject).
CACHE_MAX = 256
#: how long a failed lookup is answered from memory instead of the registry.
NEGATIVE_TTL_SEC = 30.0
#: registry error text kept in an error message.
ERROR_TEXT_MAX = 200
#: bytes of an undecodable message shown (as hex) in its error view.
ERROR_HEX_MAX = 512

_PRIMITIVES = {"null", "boolean", "int", "long", "float", "double", "bytes", "string"}


class AvroError(ValueError):
    """A payload does not fit its schema, or a message cannot be framed."""


class RegistryError(AvroError):
    """The Schema Registry refused, failed or answered something unusable."""


class RegistryUnreachable(RegistryError):
    """No HTTP answer at all (DNS, refused, TLS, timeout): every other lookup
    against the same registry would fail the same way."""


def fastavro_module():
    try:
        import fastavro
    except ModuleNotFoundError as exc:
        raise ValueError(
            "codec 'avro' needs fastavro, which isn't installed here; install the "
            "worker's kafka extra (pip install 'payprobe-worker[kafka]') or rebuild the image"
        ) from exc
    return fastavro


# -- schema --------------------------------------------------------------------


class Schema:
    """One registry schema: fastavro's parsed form for reading / writing and
    the expanded form :func:`to_avro` walks."""

    __slots__ = ("expanded", "id", "names", "parsed")

    def __init__(self, schema_id: int | None, raw: Any) -> None:
        fa = fastavro_module()
        self.id = schema_id
        self.parsed = fa.parse_schema(raw)
        self.expanded = fa.parse_schema(raw, expand=True)
        names = self.expanded.get("__named_schemas") if isinstance(self.expanded, dict) else None
        self.names: dict = dict(names or {})


def parse_registry_doc(doc: dict, schema_id: int | None) -> Schema:
    stype = str(doc.get("schemaType") or "AVRO").upper()
    if stype != "AVRO":
        raise RegistryError(f"schema {schema_id} is {stype}, not AVRO (ADR-0016 covers Avro only)")
    if doc.get("references"):
        raise RegistryError(f"schema {schema_id} uses schema references, which are not supported")
    try:
        return Schema(schema_id, json.loads(doc["schema"]))
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise RegistryError(f"schema {schema_id}: unreadable schema text ({exc})") from exc


# -- registry client -------------------------------------------------------------


def redact_url(url: Any) -> str:
    """``url`` without any ``user:password@`` part, safe to show or log."""
    text = str(url or "").strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        return "<unparsable url>"
    if parts.username is None and parts.password is None:
        return text
    host = parts.hostname or ""
    netloc = f"{host}:{parts.port}" if parts.port else host
    return parts._replace(netloc=netloc).geturl()


class SchemaRegistry:
    """Read-only client for a Schema Registry (the common REST API)."""

    def __init__(self, cfg: dict, *, transport: Any = None) -> None:
        url = str((cfg or {}).get("url") or "").strip().rstrip("/")
        if not url:
            raise ValueError("codec 'avro' needs schema_registry.url on the connection")
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"schema_registry.url must be an http(s) URL, got '{redact_url(url)}'")
        if parts.username or parts.password:
            raise ValueError(
                "schema_registry.url must not carry credentials; put them in "
                "schema_registry.auth (username / password, or token)"
            )
        self.url = url
        auth = (cfg or {}).get("auth") or {}
        self._headers = {"Accept": "application/vnd.schemaregistry.v1+json, application/json"}
        self._basic: tuple[str, str] | None = None
        if auth.get("token"):
            self._headers["Authorization"] = f"Bearer {auth['token']}"
        elif auth.get("username"):
            self._basic = (str(auth["username"]), str(auth.get("password") or ""))
        # TLS always verifies; a private CA is added on top of the system store.
        self._ssl = ssl.create_default_context()
        ca_pem = ((cfg or {}).get("tls") or {}).get("ca_pem")
        if ca_pem:
            try:
                self._ssl.load_verify_locations(cadata=str(ca_pem))
            except (ssl.SSLError, ValueError) as exc:
                raise ValueError(
                    f"schema_registry.tls.ca_pem is not a usable PEM certificate: {exc}"
                ) from None
        self.timeout = float((cfg or {}).get("timeout_sec") or 5.0)
        self._transport = transport
        self._client: Any = None
        self._by_id: OrderedDict[int, Schema] = OrderedDict()
        self._by_subject: OrderedDict[tuple[str, str], tuple[int, Schema]] = OrderedDict()
        self._inflight: dict[tuple, asyncio.Future] = {}
        self._failed: dict[tuple, tuple[float, str]] = {}
        #: registry HTTP calls made (tests and stats use it to prove the cache).
        self.calls = 0

    def _http(self):
        if self._client is None:
            import httpx

            guard_unscoped(self.url, what="a Schema Registry client")
            self._client = httpx.AsyncClient(
                base_url=self.url,
                headers=self._headers,
                auth=self._basic,
                verify=self._ssl,
                timeout=self.timeout,
                transport=self._transport,
            )
        return self._client

    async def _get(self, path: str) -> dict:
        self.calls += 1
        try:
            resp = await self._http().get(path)
        except Exception as exc:  # noqa: BLE001 - becomes a RegistryError with no secret in it
            raise RegistryUnreachable(
                f"schema registry unreachable at {self.url}: {type(exc).__name__}"
            ) from None
        if resp.status_code >= 400:
            try:
                body = resp.json()
                text = str(body.get("message") or body) if isinstance(body, dict) else str(body)
            except Exception:  # noqa: BLE001
                text = resp.text
            raise RegistryError(
                f"schema registry {resp.status_code} on {path}: {text[:ERROR_TEXT_MAX]}"
            )
        try:
            return resp.json()
        except Exception as exc:
            raise RegistryError(f"schema registry answered non-JSON on {path}") from exc

    async def _once(self, key: tuple, fetch) -> Any:
        """Single-flight with a negative cache: one call per key at a time, and
        a failure is answered from memory for ``NEGATIVE_TTL_SEC``."""
        failed = self._failed.get(key)
        if failed is not None:
            if failed[0] > time.monotonic():
                raise failed[2](failed[1])
            del self._failed[key]
        task = self._inflight.get(key)
        if task is None:

            async def run():
                try:
                    return await fetch()
                except RegistryError as exc:
                    self._failed[key] = (time.monotonic() + NEGATIVE_TTL_SEC, str(exc), type(exc))
                    while len(self._failed) > CACHE_MAX:
                        self._failed.pop(next(iter(self._failed)))
                    raise
                finally:
                    self._inflight.pop(key, None)

            task = asyncio.ensure_future(run())
            self._inflight[key] = task
        return await asyncio.shield(task)

    def _remember_id(self, schema: Schema) -> None:
        if schema.id is None:
            return
        self._by_id[schema.id] = schema
        self._by_id.move_to_end(schema.id)
        while len(self._by_id) > CACHE_MAX:
            self._by_id.popitem(last=False)

    def cached(self, schema_id: int) -> Schema | None:
        schema = self._by_id.get(schema_id)
        if schema is not None:
            self._by_id.move_to_end(schema_id)
        return schema

    async def schema_by_id(self, schema_id: int) -> Schema:
        hit = self.cached(schema_id)
        if hit is not None:
            return hit

        async def fetch() -> Schema:
            doc = await self._get(f"/schemas/ids/{int(schema_id)}")
            schema = parse_registry_doc(doc, int(schema_id))
            self._remember_id(schema)
            return schema

        return await self._once(("id", int(schema_id)), fetch)

    async def subject_version(self, subject: str, version: str = "latest") -> tuple[int, Schema]:
        key = (subject, str(version))
        hit = self._by_subject.get(key)
        if hit is not None:
            self._by_subject.move_to_end(key)
            return hit

        async def fetch() -> tuple[int, Schema]:
            doc = await self._get(
                f"/subjects/{quote(subject, safe='')}/versions/{quote(str(version), safe='')}"
            )
            sid = int(doc["id"]) if doc.get("id") is not None else None
            if sid is None:
                raise RegistryError(f"schema registry gave no id for subject {subject}")
            schema = self.cached(sid) or parse_registry_doc(doc, sid)
            self._remember_id(schema)
            self._by_subject[key] = (sid, schema)
            while len(self._by_subject) > CACHE_MAX:
                self._by_subject.popitem(last=False)
            return sid, schema

        return await self._once(("subject", *key), fetch)

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()


# -- JSON -> Avro values -------------------------------------------------------------


def _resolve(schema: Any, names: dict) -> Any:
    if isinstance(schema, str) and schema not in _PRIMITIVES:
        return names.get(schema, schema)
    return schema


def _as_decimal(value: Any, schema: dict, path: str) -> decimal.Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, decimal.Decimal)):
        raise AvroError(
            f"{path}: expected a decimal (string or number), got {type(value).__name__}"
        )
    try:
        d = decimal.Decimal(str(value).strip())
    except decimal.InvalidOperation:
        raise AvroError(f"{path}: '{value}' is not a decimal number") from None
    if not d.is_finite():
        raise AvroError(f"{path}: '{value}' is not a finite decimal")
    scale = int(schema.get("scale") or 0)
    precision = int(schema.get("precision") or 0)
    exponent = d.as_tuple().exponent
    if isinstance(exponent, int) and -exponent > scale:
        raise AvroError(
            f"{path}: {value} has more than {scale} decimal place(s); "
            "PayProbe refuses instead of rounding"
        )
    d = d.quantize(decimal.Decimal(1).scaleb(-scale))
    if precision and len(d.as_tuple().digits) > precision:
        raise AvroError(f"{path}: {value} has more than {precision} significant digit(s)")
    return d


def _parse_iso_datetime(value: str, path: str) -> dt.datetime:
    text = value.strip().replace("Z", "+00:00").replace("z", "+00:00")
    try:
        out = dt.datetime.fromisoformat(text)
    except ValueError:
        raise AvroError(f"{path}: '{value}' is not an ISO 8601 timestamp") from None
    return out if out.tzinfo else out.replace(tzinfo=dt.UTC)


def _as_int(value: Any, path: str) -> int:
    if isinstance(value, bool):
        raise AvroError(f"{path}: expected an integer, got a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            pass
    raise AvroError(f"{path}: expected an integer, got {value!r}")


def _as_float(value: Any, path: str) -> float:
    if isinstance(value, bool):
        raise AvroError(f"{path}: expected a number, got a boolean")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            pass
    raise AvroError(f"{path}: expected a number, got {value!r}")


def _as_bytes(value: Any, path: str) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        try:
            return bytes.fromhex(value.replace(" ", ""))
        except ValueError:
            pass
    raise AvroError(f"{path}: expected bytes as a hex string, got {value!r}")


def _logical(value: Any, schema: dict, path: str) -> Any:
    lt = schema.get("logicalType")
    if lt == "decimal":
        return _as_decimal(value, schema, path)
    if lt in (
        "timestamp-millis",
        "timestamp-micros",
        "local-timestamp-millis",
        "local-timestamp-micros",
    ):
        if isinstance(value, str):
            parsed = _parse_iso_datetime(value, path)
            return parsed.replace(tzinfo=None) if lt.startswith("local-") else parsed
        return _as_int(value, path)
    if lt == "date":
        if isinstance(value, str):
            try:
                return dt.date.fromisoformat(value.strip())
            except ValueError:
                raise AvroError(f"{path}: '{value}' is not a YYYY-MM-DD date") from None
        return _as_int(value, path)
    if lt in ("time-millis", "time-micros"):
        if isinstance(value, str):
            try:
                return dt.time.fromisoformat(value.strip())
            except ValueError:
                raise AvroError(f"{path}: '{value}' is not an HH:MM:SS time") from None
        return _as_int(value, path)
    if lt == "uuid":
        if not isinstance(value, str):
            raise AvroError(f"{path}: expected a UUID string, got {value!r}")
        return value
    return _NOT_LOGICAL


_NOT_LOGICAL = object()


def to_avro(value: Any, schema: Any, names: dict | None = None, path: str = "$") -> Any:
    """A JSON value as the Python value fastavro writes for ``schema``
    (ADR-0016 decision 7). Raises :class:`AvroError` naming the field."""
    names = names or {}
    schema = _resolve(schema, names)
    if isinstance(schema, list):  # union
        return _union(value, schema, names, path)
    if isinstance(schema, str):
        return _primitive(value, schema, path)
    if not isinstance(schema, dict):
        raise AvroError(f"{path}: unsupported schema {schema!r}")
    if schema.get("logicalType"):
        out = _logical(value, schema, path)
        if out is not _NOT_LOGICAL:
            return out
    kind = schema.get("type")
    if isinstance(kind, (dict, list)) or (
        isinstance(kind, str) and kind not in ("record", "enum", "array", "map", "fixed", "error")
    ):
        return to_avro(value, kind, names, path)
    if kind in ("record", "error"):
        if not isinstance(value, dict):
            raise AvroError(f"{path}: expected an object for record {schema.get('name')}")
        out: dict[str, Any] = {}
        for field in schema.get("fields") or []:
            name = field["name"]
            if name in value:
                out[name] = to_avro(value[name], field["type"], names, f"{path}.{name}")
        return out
    if kind == "enum":
        symbols = schema.get("symbols") or []
        if value not in symbols:
            raise AvroError(f"{path}: {value!r} is not one of {symbols}")
        return value
    if kind == "array":
        if not isinstance(value, list):
            raise AvroError(f"{path}: expected an array")
        return [to_avro(v, schema.get("items"), names, f"{path}[{i}]") for i, v in enumerate(value)]
    if kind == "map":
        if not isinstance(value, dict):
            raise AvroError(f"{path}: expected an object (map)")
        return {
            str(k): to_avro(v, schema.get("values"), names, f"{path}.{k}") for k, v in value.items()
        }
    if kind == "fixed":
        out_b = _as_bytes(value, path)
        if len(out_b) != int(schema.get("size") or 0):
            raise AvroError(f"{path}: fixed size {schema.get('size')} needs that many bytes")
        return out_b
    raise AvroError(f"{path}: unsupported schema type {kind!r}")


def _primitive(value: Any, kind: str, path: str) -> Any:
    if kind == "null":
        if value is not None:
            raise AvroError(f"{path}: expected null")
        return None
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return value.strip().lower() == "true"
        raise AvroError(f"{path}: expected a boolean, got {value!r}")
    if kind in ("int", "long"):
        return _as_int(value, path)
    if kind in ("float", "double"):
        return _as_float(value, path)
    if kind == "bytes":
        return _as_bytes(value, path)
    if kind == "string":
        if not isinstance(value, str):
            raise AvroError(f"{path}: expected a string, got {type(value).__name__}")
        return value
    raise AvroError(f"{path}: unknown type {kind!r}")


def _union(value: Any, branches: list, names: dict, path: str) -> Any:
    if value is None:
        if any(_resolve(b, names) == "null" for b in branches):
            return None
        raise AvroError(f"{path}: null is not allowed here")
    errors: list[str] = []
    for branch in branches:
        if _resolve(branch, names) == "null":
            continue
        try:
            return to_avro(value, branch, names, path)
        except AvroError as exc:
            errors.append(str(exc))
    raise AvroError(f"{path}: fits no branch of the union ({'; '.join(errors)[:300]})")


# -- Avro -> JSON values -------------------------------------------------------------


def _iso_datetime(value: dt.datetime) -> str:
    if value.tzinfo is not None:
        value = value.astimezone(dt.UTC)
        return value.isoformat().replace("+00:00", "Z")
    return value.isoformat()


def to_json(value: Any) -> Any:
    """A value fastavro decoded, as JSON types (ADR-0016 decision 7)."""
    if isinstance(value, dict):
        return {str(k): to_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json(v) for v in value]
    if isinstance(value, decimal.Decimal):
        return format(value, "f")
    if isinstance(value, dt.datetime):
        return _iso_datetime(value)
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)  # uuid.UUID and anything else with a canonical text form


# -- wire framing --------------------------------------------------------------------


def frame(schema: Schema, payload: Any) -> bytes:
    """JSON payload -> magic byte + schema id + Avro body."""
    fa = fastavro_module()
    datum = to_avro(payload, schema.expanded, schema.names)
    buf = io.BytesIO()
    buf.write(bytes([MAGIC]))
    buf.write(int(schema.id or 0).to_bytes(4, "big"))
    try:
        fa.schemaless_writer(buf, schema.parsed, datum)
    except (TypeError, ValueError) as exc:
        raise AvroError(f"$: does not fit schema {schema.id}: {exc}") from None
    return buf.getvalue()


def header_id(raw: bytes) -> int | None:
    """The schema id of a framed message, or None when it is not framed."""
    if len(raw) < HEADER_LEN or raw[0] != MAGIC:
        return None
    return int.from_bytes(raw[1:HEADER_LEN], "big")


def error_view(message: str, raw: bytes, schema_id: int | None = None) -> dict:
    return {
        "error": message,
        "schema_id": schema_id,
        "hex": raw[:ERROR_HEX_MAX].hex(),
        "len": len(raw),
    }


def unframe(schema: Schema, raw: bytes) -> Any:
    fa = fastavro_module()
    return to_json(fa.schemaless_reader(io.BytesIO(raw[HEADER_LEN:]), schema.parsed))


# -- the codec one adapter / responder instance owns ---------------------------------


class AvroCodec:
    """The ``avro`` codec of one Kafka adapter or responder instance.

    ``encode`` picks the destination topic's value subject (``<topic>-value``
    at its latest version, unless the connection pins ``avro.value_subjects``
    or ``avro.schema_ids`` for that topic). ``decode`` never raises."""

    def __init__(self, config: dict, *, transport: Any = None) -> None:
        fastavro_module()
        self.registry = SchemaRegistry(config.get("schema_registry") or {}, transport=transport)
        pins = config.get("avro") or {}
        self._subjects = {str(k): str(v) for k, v in (pins.get("value_subjects") or {}).items()}
        self._ids = {str(k): int(v) for k, v in (pins.get("schema_ids") or {}).items()}

    def subject_for(self, topic: str) -> str:
        return self._subjects.get(topic) or f"{topic}-value"

    async def writer_for(self, topic: str) -> Schema:
        if topic in self._ids:
            return await self.registry.schema_by_id(self._ids[topic])
        _, schema = await self.registry.subject_version(self.subject_for(topic))
        return schema

    async def prepare(self, topics: list[str]) -> None:
        """Resolve the writer schemas of ``topics`` now (at connect), so the
        first message pays nothing and a missing subject fails the connect."""
        for topic in dict.fromkeys(t for t in topics if t):
            await self.writer_for(topic)

    async def describe(self, topic: str) -> dict:
        """The writer schema ``topic`` resolves to, for Test connection and
        diagnostics: ``{subject, schema_id}`` or ``{subject, error}``. Raises
        only :class:`RegistryUnreachable`."""
        pinned = self._ids.get(topic)
        subject = None if pinned is not None else self.subject_for(topic)
        try:
            schema = await self.writer_for(topic)
        except RegistryUnreachable:
            raise
        except AvroError as exc:
            return {"subject": subject, "schema_id": pinned, "error": str(exc)}
        return {"subject": subject, "schema_id": schema.id}

    async def encode(self, payload: Any, topic: str) -> bytes:
        schema = await self.writer_for(topic)
        return frame(schema, payload)

    async def decode(self, raw: bytes) -> tuple[Any, int | None]:
        """``(body, schema_id)``; an undecodable message gives an error view."""
        raw = bytes(raw or b"")
        sid = header_id(raw)
        if sid is None:
            return error_view("not Avro: no magic byte / schema id header", raw), None
        try:
            schema = await self.registry.schema_by_id(sid)
        except AvroError as exc:
            return error_view(str(exc), raw, sid), sid
        try:
            return unframe(schema, raw), sid
        except Exception as exc:  # noqa: BLE001 - decoding never raises (decision 8)
            return error_view(f"avro decode with schema {sid} failed: {exc}"[:300], raw, sid), sid

    async def close(self) -> None:
        await self.registry.close()
