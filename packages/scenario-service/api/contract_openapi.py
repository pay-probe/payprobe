"""Read an OpenAPI 3 document into contract operations (ADR-0022, Decisions
33 to 35 and 41).

The document is an upload: untrusted, 2 MiB at most. This module reads it and
nothing else. It opens no file and no socket: an external ``$ref`` is never
followed. Every walk is bounded (reference depth, sample depth, sample size,
operation count), so a document built to expand cannot hold the service.

What comes out is what the registry keeps: the operations, each with the
action it proposes for the connection and a sample payload. Security schemes,
server hosts, descriptions past the first line and every other part of the
document are dropped. A sample value under a secret-named key is emptied.

Pure functions. No I/O, no service imports beyond the secret-key matcher.
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

import yaml
from payprobe_common.crypto import is_secret_key
from payprobe_common.http_actions import WRITE_METHODS

#: The size bound of an uploaded document (Decision 17).
MAX_BYTES = 2 * 1024 * 1024
MAX_OPERATIONS = 2000
MAX_PARAMS = 50
MAX_REF_DEPTH = 8
MAX_SAMPLE_DEPTH = 6
#: Nodes one sample payload may hold; past it the rest is left out.
MAX_SAMPLE_NODES = 300
MAX_PROPERTIES = 60
MAX_STRING = 500

METHODS = ("get", "put", "post", "delete", "patch", "head", "options")

#: An ``operationId`` that can be an action name as it is.
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
#: A path parameter name ``${request.<name>}`` can reference.
PATH_PARAM_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_PATH_PARAM = re.compile(r"\{([^{}]*)\}")

try:  # the C loader is several times faster on a 2 MiB document
    _YamlLoader = yaml.CSafeLoader
except AttributeError:  # pragma: no cover - PyYAML built without libyaml
    _YamlLoader = yaml.SafeLoader


class ContractError(ValueError):
    """The upload cannot be read as a contract. The message is for the person
    who uploaded it."""


# -- the document -------------------------------------------------------------


def load_document(raw: bytes) -> dict[str, Any]:
    """The uploaded bytes as a mapping: JSON when it starts with ``{``, else
    YAML read by the safe loader."""
    if len(raw) > MAX_BYTES:
        raise ContractError(f"the document is larger than {MAX_BYTES} bytes")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ContractError("the document is not UTF-8 text") from None
    if not text.strip():
        raise ContractError("the document is empty")
    if text.lstrip().startswith("{"):
        try:
            doc = json.loads(text)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise ContractError(f"the document is not valid JSON: {exc}") from None
    else:
        try:
            doc = yaml.load(text, Loader=_YamlLoader)
        except (yaml.YAMLError, RecursionError) as exc:
            where = getattr(exc, "problem_mark", None)
            line = f" (line {where.line + 1})" if where is not None else ""
            raise ContractError(f"the document is not valid YAML{line}") from None
    if not isinstance(doc, dict):
        raise ContractError("the document is not an object")
    return doc


def _pointer(doc: dict[str, Any], ref: str) -> Any:
    node: Any = doc
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return None
    return node


def _deref(node: Any, doc: dict[str, Any]) -> Any:
    """``node`` with a local ``$ref`` followed. An external reference, a
    missing target, a cycle and a chain past the depth bound give ``{}``."""
    seen: set[str] = set()
    while isinstance(node, dict) and "$ref" in node:
        ref = node["$ref"]
        if (
            not isinstance(ref, str)
            or not ref.startswith("#/")
            or ref in seen
            or len(seen) >= MAX_REF_DEPTH
        ):
            return {}
        seen.add(ref)
        node = _pointer(doc, ref)
    return node if node is not None else {}


def _clip(value: Any, limit: int = MAX_STRING) -> str:
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    return text.strip()[:limit]


def _first_line(value: Any, limit: int = 200) -> str:
    return _clip(_clip(value, 2000).split("\n", 1)[0], limit)


# -- sample payloads ----------------------------------------------------------


class _Budget:
    def __init__(self) -> None:
        self.left = MAX_SAMPLE_NODES

    def take(self) -> bool:
        self.left -= 1
        return self.left >= 0


def _bounded(value: Any, budget: _Budget, depth: int = 0) -> Any:
    """A literal from the document (an example, a default) copied under the
    same bounds as a generated sample."""
    if not budget.take() or depth > MAX_SAMPLE_DEPTH:
        return None
    if isinstance(value, dict):
        return {
            str(k)[:80]: _bounded(v, budget, depth + 1)
            for k, v in list(value.items())[:MAX_PROPERTIES]
        }
    if isinstance(value, (list, tuple)):
        return [_bounded(v, budget, depth + 1) for v in list(value)[:5]]
    if isinstance(value, str):
        return value[:MAX_STRING]
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return str(value)[:MAX_STRING]  # a YAML date and the like


def _literal(schema: dict[str, Any]) -> tuple[bool, Any]:
    """The value a schema names itself, if any."""
    if "example" in schema:
        return True, schema["example"]
    examples = schema.get("examples")
    if isinstance(examples, list) and examples:
        return True, examples[0]
    if "default" in schema:
        return True, schema["default"]
    if "const" in schema:
        return True, schema["const"]
    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        return True, enum[0]
    return False, None


def _sample(schema: Any, doc: dict[str, Any], budget: _Budget, depth: int = 0) -> Any:
    """A value of the shape a schema describes: the schema's own example when
    it has one, else an empty value of its type."""
    schema = _deref(schema, doc)
    if not isinstance(schema, dict) or depth > MAX_SAMPLE_DEPTH or not budget.take():
        return None
    found, value = _literal(schema)
    if found:
        return _bounded(value, budget, depth)
    parts = schema.get("allOf")
    if isinstance(parts, list) and parts:
        merged: dict[str, Any] = {}
        for part in parts[:10]:
            piece = _sample(part, doc, budget, depth + 1)
            if isinstance(piece, dict):
                merged.update(piece)
        own = _properties(schema, doc, budget, depth)
        merged.update(own)
        return merged
    for key in ("oneOf", "anyOf"):
        options = schema.get(key)
        if isinstance(options, list) and options:
            return _sample(options[0], doc, budget, depth + 1)
    kind = schema.get("type")
    if isinstance(kind, list):  # OpenAPI 3.1: ["string", "null"]
        kind = next((k for k in kind if k != "null"), None)
    if kind == "object" or isinstance(schema.get("properties"), dict):
        return _properties(schema, doc, budget, depth)
    if kind == "array":
        item = _sample(schema.get("items"), doc, budget, depth + 1)
        return [] if item is None else [item]
    if kind == "string":
        return ""
    if kind in ("integer", "number"):
        return 0
    if kind == "boolean":
        return False
    return None


def _properties(
    schema: dict[str, Any], doc: dict[str, Any], budget: _Budget, depth: int
) -> dict[str, Any]:
    props = schema.get("properties")
    out: dict[str, Any] = {}
    for name, sub in list(props.items())[:MAX_PROPERTIES] if isinstance(props, dict) else []:
        if isinstance(sub, dict) and _deref(sub, doc).get("readOnly") is True:
            continue  # the server sets it; a request does not send it
        out[str(name)[:80]] = _sample(sub, doc, budget, depth + 1)
    return out


def scrub_secrets(value: Any, parent: str | None = None) -> Any:
    """``value`` with every secret-named key emptied (Decision 41)."""
    if isinstance(value, dict):
        return {
            k: "" if is_secret_key(str(k), parent) else scrub_secrets(v, str(k))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [scrub_secrets(v, parent) for v in value]
    return value


def _media_sample(media: Any, doc: dict[str, Any], budget: _Budget) -> Any:
    media = _deref(media, doc)
    if not isinstance(media, dict):
        return None
    if "example" in media:
        return _bounded(media["example"], budget)
    examples = media.get("examples")
    if isinstance(examples, dict):
        for entry in examples.values():
            entry = _deref(entry, doc)
            if isinstance(entry, dict) and "value" in entry:
                return _bounded(entry["value"], budget)
    return _sample(media.get("schema"), doc, budget)


# -- operations ---------------------------------------------------------------


def _params(items: Any, doc: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for item in items[: MAX_PARAMS * 2] if isinstance(items, list) else []:
        item = _deref(item, doc)
        if not isinstance(item, dict):
            continue
        name, where = _clip(item.get("name"), 80), _clip(item.get("in"), 10).lower()
        if not name or where not in ("path", "query", "header", "cookie"):
            continue
        out[(name, where)] = item
    return out


def _param_sample(item: dict[str, Any], doc: dict[str, Any], budget: _Budget) -> Any:
    if "example" in item:
        return _bounded(item["example"], budget)
    value = _sample(item.get("schema"), doc, budget)
    return "" if value is None else value


def _param_type(item: dict[str, Any], doc: dict[str, Any]) -> str:
    schema = _deref(item.get("schema"), doc)
    kind = schema.get("type") if isinstance(schema, dict) else None
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), None)
    return _clip(kind, 20) or "string"


def _body(operation: dict[str, Any], doc: dict[str, Any], budget: _Budget):
    """``(kind, sample, issue)`` of an operation's request body. ``kind`` is
    ``none``, ``json``, ``form`` or ``other``."""
    body = _deref(operation.get("requestBody"), doc)
    content = body.get("content") if isinstance(body, dict) else None
    if not isinstance(content, dict) or not content:
        return "none", None, ""
    types = {str(k).split(";", 1)[0].strip().lower(): v for k, v in content.items()}
    for name, media in types.items():
        if name == "application/json" or name.endswith("+json"):
            sample = _media_sample(media, doc, budget)
            if isinstance(sample, dict):
                return "json", sample, ""
            return "json", None, (
                "The body is not a JSON object. The request is created with "
                "the parameters only."
            )
    if "application/x-www-form-urlencoded" in types:
        sample = _media_sample(types["application/x-www-form-urlencoded"], doc, budget)
        return "form", sample if isinstance(sample, dict) else {}, ""
    first = next(iter(types))
    return "other", None, (
        f"A body of {first[:60]} is not generated. The request is created "
        "with the parameters only."
    )


def _derived_name(method: str, path: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", path)
    return ("_".join([method.lower(), *words]) if words else f"{method.lower()}_root")[:80]


def _status(codes: list[str]) -> int | None:
    """The lowest documented 2xx answer."""
    ok = sorted(int(c) for c in codes if c.isdigit() and 200 <= int(c) <= 299)
    return ok[0] if ok else None


def _operation(
    method: str, path: str, item: dict[str, Any], operation: dict[str, Any],
    doc: dict[str, Any], taken: set[str],
) -> dict[str, Any]:
    budget = _Budget()
    params = {**_params(item.get("parameters"), doc), **_params(operation.get("parameters"), doc)}
    issue = ""

    in_path = _PATH_PARAM.findall(path)
    bad = [p for p in in_path if not PATH_PARAM_RE.match(p)]
    if len(path) > MAX_STRING:
        issue = "The path is longer than 500 characters. It is not offered as a request."
    elif bad:
        issue = (
            f"The path parameter '{bad[0][:40]}' cannot be referenced from a "
            "payload. It is not offered as a request."
        )
    offered = not issue

    kind, body_sample, body_issue = _body(operation, doc, budget)
    issue = issue or body_issue
    body_keys = set(body_sample) if isinstance(body_sample, dict) else set()

    listed: list[dict[str, Any]] = []
    payload: dict[str, Any] = {}
    # every path parameter of the template is needed to build the URL, named
    # in ``parameters`` or not
    for name in in_path:
        spec = params.get((name, "path"), {})
        payload[name] = _param_sample(spec, doc, budget) if spec else ""
    query: list[str] = []
    for (name, where), spec in list(params.items())[:MAX_PARAMS]:
        required = where == "path" or spec.get("required") is True
        listed.append(
            {"name": name, "location": where, "required": required,
             "type": _param_type(spec, doc)}
        )
        if where == "query":
            query.append(name)
            if required and name not in payload:
                payload[name] = _param_sample(spec, doc, budget)
    if isinstance(body_sample, dict):
        payload.update(body_sample)  # on a clash the body's field is the one sent

    upper = method.upper()
    action: dict[str, Any] = {
        "method": upper,
        "path": _PATH_PARAM.sub(lambda m: "${request." + m.group(1) + "}", path),
    }
    if query:
        action["query"] = query
    if upper in WRITE_METHODS:
        omit = [n for n in dict.fromkeys([*in_path, *query]) if n not in body_keys]
        if omit:
            action["body_omit"] = omit
    if kind == "form":
        action["content_type"] = "form"

    wanted = _clip(operation.get("operationId"), 200)
    name = wanted if NAME_RE.match(wanted) else _derived_name(method, path)
    base, n = name, 1
    while name in taken:
        n += 1
        name = f"{base[:76]}_{n}"
    taken.add(name)

    responses = operation.get("responses")
    codes = sorted(str(c)[:10] for c in responses)[:20] if isinstance(responses, dict) else []
    tags = operation.get("tags")
    return {
        "id": f"{upper} {path}",
        "name": name,
        "method": upper,
        "path": path,
        "summary": _first_line(operation.get("summary") or operation.get("description")),
        "tag": _clip(tags[0], 60) if isinstance(tags, list) and tags else "",
        "deprecated": operation.get("deprecated") is True,
        "params": listed,
        "body": kind,
        "payload": scrub_secrets(payload),
        "responses": codes,
        "status": _status(codes),
        "issue": issue,
        "offered": offered,
        "action": action,
    }


def _server_paths(doc: dict[str, Any]) -> list[str]:
    """The path part of each server URL, never the host."""
    out: list[str] = []
    servers = doc.get("servers")
    for server in servers[:10] if isinstance(servers, list) else []:
        url = _clip(server.get("url") if isinstance(server, dict) else "", 2000)
        try:
            path = urlsplit(url).path if "://" in url else url.split("?", 1)[0]
        except ValueError:
            continue
        path = path.rstrip("/")
        if path and path not in out:
            out.append(path[:200])
    return out[:5]


def parse_openapi(doc: dict[str, Any]) -> dict[str, Any]:
    """The contract a document describes: ``{kind, title, version, openapi,
    server_paths, operations}``. Raises :class:`ContractError` with a message
    for the uploader."""
    if "swagger" in doc:
        raise ContractError(
            "this is a Swagger 2 document. Only OpenAPI 3.0 and 3.1 are read: "
            "convert it first"
        )
    version = _clip(doc.get("openapi"), 20)
    if not version.startswith("3."):
        raise ContractError(
            "the document has no `openapi: 3.x` field. Only OpenAPI 3.0 and 3.1 are read"
        )
    paths = doc.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise ContractError("the document has no paths")
    info = doc.get("info") if isinstance(doc.get("info"), dict) else {}

    operations: list[dict[str, Any]] = []
    taken: set[str] = set()
    for path, item in paths.items():
        path = str(path)
        if not path.startswith("/"):
            continue  # an ``x-`` extension beside the paths
        item = _deref(item, doc)
        if not isinstance(item, dict):
            continue
        for method in METHODS:
            operation = item.get(method)
            if not isinstance(operation, dict):
                continue
            if len(operations) >= MAX_OPERATIONS:
                raise ContractError(
                    f"the document has more than {MAX_OPERATIONS} operations"
                )
            operations.append(_operation(method, path, item, operation, doc, taken))
    if not operations:
        raise ContractError("the document describes no operation")
    operations.sort(key=lambda o: (o["path"], METHODS.index(o["method"].lower())))
    return {
        "kind": "openapi",
        "title": _clip(info.get("title"), 200),
        "version": _clip(info.get("version"), 60),
        "openapi": version,
        "server_paths": _server_paths(doc),
        "operations": operations,
    }
