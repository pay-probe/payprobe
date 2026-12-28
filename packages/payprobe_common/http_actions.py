"""What an ``http`` connection sends for an action (ADR-0022, Decisions 37, 38).

One home for the rule, with two callers:

* the worker's ``HttpAdapter``, when it builds the request of a step, and
* the contract view in scenario-service, which answers "which operations of
  the contract does a step already call" without sending anything.

The rule, as the adapter applies it:

1. The connection's own ``actions[name]`` gives the method and the path.
2. A name the connection does not hold is sent to the name itself when it
   holds a ``/`` (a bare ``/health``), else to ``/``. The method is ``POST``
   with a payload and ``GET`` without one.
3. Two opt-in keys of an action shape the payload: ``query`` names the
   payload keys sent as query parameters when the payload holds them, and
   ``body_omit`` names the payload keys kept out of the body. An action
   without them is sent as before: the whole payload is the body.

Pure functions over plain dicts. No I/O, no service imports.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

#: Methods that carry the payload as a body.
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")

#: A parameter in a path: ``${request.id}`` as the adapter writes it, or
#: ``{id}`` as a contract writes it.
_PARAM = re.compile(r"\$\{[^}]*\}|\{[^}]*\}")


def resolve_action(
    actions: Mapping[str, Any] | None, action: str, has_payload: bool
) -> tuple[dict[str, Any], str, str]:
    """``(spec, method, path)`` of ``action`` on a connection whose named
    actions are ``actions``. ``spec`` is ``{}`` for a name it does not hold."""
    spec = (actions or {}).get(action)
    spec = dict(spec) if isinstance(spec, Mapping) else {}
    method = str(spec.get("method") or ("POST" if has_payload else "GET")).upper()
    path = spec.get("path", action if "/" in action else "/")
    return spec, method, str(path if path is not None else "")


def template_key(method: str, path: str) -> str:
    """The comparison key of a call: the method and the path template with the
    parameter names removed, the query string cut and a trailing slash
    dropped. ``GET /orders/${request.id}?x=1`` and ``get /orders/{orderId}/``
    give the same key."""
    p = str(path or "").split("?", 1)[0].split("#", 1)[0]
    p = _PARAM.sub("{}", p)
    if not p.startswith("/"):
        p = "/" + p
    if len(p) > 1:
        p = p.rstrip("/") or "/"
    return f"{str(method or '').upper()} {p}"


def _text(value: Any) -> str:
    """A payload value as a query parameter."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return ",".join(_text(v) for v in value)
    return str(value)


def query_and_body(spec: Mapping[str, Any], payload: Any) -> tuple[list[tuple[str, str]], Any]:
    """Split a payload by an action's ``query`` and ``body_omit`` keys:
    ``(query pairs, body)``. Without the keys, or with a payload that is not
    an object, the answer is ``([], payload)``."""
    if not isinstance(payload, Mapping):
        return [], payload
    names = spec.get("query")
    query = [
        (str(k), _text(payload[k]))
        for k in (names if isinstance(names, (list, tuple)) else [])
        if payload.get(k) is not None
    ]
    omit = spec.get("body_omit")
    omit = {str(k) for k in omit} if isinstance(omit, (list, tuple)) else set()
    if not omit:
        return query, payload
    return query, {k: v for k, v in payload.items() if k not in omit}
