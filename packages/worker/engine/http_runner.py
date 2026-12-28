"""Execution of ``http`` nodes — outbound HTTP requests, n8n-style.

An ``http`` node performs a single HTTP request and exposes the response as
``${node_id.response.*}`` (``status_code``, ``headers``, ``body``). Like every
other node it can interpolate ``${...}`` references in its URL, query params,
headers and body, so a request can be built from earlier step results.

The config shape mirrors the editor panel::

    {
      "method": "GET",
      "url": "https://api.example.com/v1/txn/${step_001.response.rrn}",
      "authentication": {"type": "bearer", "token": "..."},
      "sendQueryParameters": true,  "queryParameters": [{"name", "value"}],
      "sendHeaders": true,          "headers": [{"name", "value"}],
      "sendBody": true, "contentType": "json", "body": "{ ... }",
      "options": {"timeout_ms": 30000, "followRedirects": true,
                  "ignoreSsl": false, "responseFormat": "auto"}
    }
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from payprobe_common import security_scope
from payprobe_common.redact import mask_cards_in_logger
from payprobe_common.security_scope import Scope, ScopeError, guard_connect, guard_send

from .variables import UnresolvedReferenceError, resolve_value

# The HTTP client logs every request line with its whole URL. A card number in
# a path or a query string is masked there (ADR-0021 Decision 12).
mask_cards_in_logger("httpx")

DEFAULT_TIMEOUT_MS = 30_000
MAX_TIMEOUT_MS = 300_000


@dataclass
class HttpResult:
    ok: bool
    status_code: int | None = None
    response: dict = field(default_factory=dict)
    request: dict = field(default_factory=dict)
    error: str | None = None


def _resolve(value: Any, context: dict) -> Any:
    try:
        return resolve_value(value, context)
    except UnresolvedReferenceError as exc:
        raise ValueError(f"unresolved reference: {exc}") from exc


def _pairs(items: Any, context: dict) -> dict[str, str]:
    """Turn ``[{"name","value"}]`` rows into a resolved {name: value} dict."""
    out: dict[str, str] = {}
    for row in items or []:
        name = str(row.get("name", "")).strip()
        if not name:
            continue
        out[name] = str(_resolve(row.get("value", ""), context))
    return out


def _build_auth(auth: dict, headers: dict, params: dict, context: dict):
    """Apply an authentication config, mutating headers/params in place.

    Returns an httpx auth tuple for Basic, else ``None``.
    """
    kind = (auth or {}).get("type", "none")
    if kind == "bearer":
        token = str(_resolve(auth.get("token", ""), context))
        headers["Authorization"] = f"Bearer {token}"
    elif kind == "basic":
        user = str(_resolve(auth.get("username", ""), context))
        pwd = str(_resolve(auth.get("password", ""), context))
        return (user, pwd)
    elif kind == "header":
        name = str(auth.get("headerName", "")).strip()
        if name:
            headers[name] = str(_resolve(auth.get("headerValue", ""), context))
    elif kind == "query":
        name = str(auth.get("paramName", "")).strip()
        if name:
            params[name] = str(_resolve(auth.get("paramValue", ""), context))
    return None


def _parse_body(text: str, content_type: str | None) -> Any:
    if content_type and "json" in content_type and text:
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text
    return text


def form_flatten(obj: Any, prefix: str = "") -> dict[str, str]:
    """Flatten a nested dict/list into provider-style bracket notation.

    ``{"card": {"number": "4242"}}`` → ``{"card[number]": "4242"}``;
    lists index: ``{"items": [{"price": 1}]}`` → ``{"items[0][price]": "1"}``.
    This is the form encoding Stripe (and Adyen's classic APIs) require —
    their endpoints reject JSON bodies (ADR-0009). Booleans render lowercase
    (``true``/``false``), ``None`` values are omitted, everything else is
    ``str()``.
    """
    out: dict[str, str] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = f"{prefix}[{k}]" if prefix else str(k)
            out.update(form_flatten(v, key))
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            out.update(form_flatten(v, f"{prefix}[{i}]"))
    elif isinstance(obj, bool):
        if prefix:
            out[prefix] = "true" if obj else "false"
    elif obj is None:
        pass
    elif prefix:
        out[prefix] = str(obj)
    return out


# -- OAuth2 client-credentials (ADR-0009 phase 0) -----------------------------
#
# One provider-agnostic token strategy: POST the token endpoint with
# ``grant_type=client_credentials``, cache the access token per
# (token_url, client_id, scope), refresh before expiry. PayPal is the first
# consumer; any OAuth2 provider config works. Credentials arrive through the
# connection document (SecretBox-encrypted at rest, plaintext here — the same
# posture as every other connection secret in the worker).

_OAUTH_TOKENS: dict[tuple[str, str, str], tuple[str, float]] = {}
_OAUTH_REFRESH_MARGIN_S = 60.0
_OAUTH_DEFAULT_TIMEOUT_S = 15.0


def scoped_client(scope: Scope, *, verify: Any = True, timeout: Any = None):
    """The HTTP client of a security run (ADR-0021).

    Every TCP connect it makes goes through ``guard_connect``: the endpoint
    must be on the record and the socket goes to an address the record was
    approved with. The URL is not rewritten, so the ``Host`` header and the
    TLS name check still use the name. Redirects are never followed (a 3xx is
    the answer) and the proxy settings of the process are ignored."""
    import httpcore
    import httpx

    class _GuardedBackend(httpcore.AsyncNetworkBackend):
        def __init__(self) -> None:
            self._inner = httpcore.AnyIOBackend()

        async def connect_tcp(
            self, host, port, timeout=None, local_address=None, socket_options=None
        ):
            address, port = await guard_connect(host, port, scope)
            return await self._inner.connect_tcp(
                address,
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )

        async def connect_unix_socket(self, path, timeout=None, socket_options=None):
            raise ScopeError("out_of_scope", "a unix socket is not a target of a security run")

        async def sleep(self, seconds: float) -> None:
            await self._inner.sleep(seconds)

    transport = httpx.AsyncHTTPTransport(verify=verify, trust_env=False)
    if not isinstance(getattr(transport, "_pool", None), httpcore.AsyncConnectionPool):
        # the one private name this relies on: refuse, never fall back to a
        # client that would connect without the guard
        raise ScopeError(
            "not_allowed", "this httpx version cannot be fenced; no http inside a security run"
        )
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=httpx.create_ssl_context(verify=verify, trust_env=False),
        network_backend=_GuardedBackend(),
    )
    return httpx.AsyncClient(
        transport=transport, follow_redirects=False, trust_env=False, timeout=timeout
    )


def _endpoint(url: str) -> tuple[str, str, int]:
    """``(scheme, host, port)`` of a URL, with the default port filled in."""
    parts = urlsplit(url)
    scheme = (parts.scheme or "").lower()
    host = parts.hostname or ""
    try:
        port = parts.port or {"http": 80, "https": 443}.get(scheme, 0)
    except ValueError:
        port = 0
    return scheme, host, port


def _forge_signature(headers: dict, cfg: dict) -> None:
    """Corrupt the webhook signature header in place (ADR-0021 ``webhook_forgery``).

    The signature header is the one the step names in ``signature_header``, or
    the first header whose name mentions "sign". Its value's last character is
    changed, so the signature is wrong but present. When no such header is sent
    the call simply goes unsigned, which a verifying receiver must also reject."""
    name = str(cfg.get("signature_header") or "").strip()
    target = name if name in headers else next((h for h in headers if "sign" in h.lower()), "")
    val = headers.get(target)
    if target and isinstance(val, str) and val:
        headers[target] = val[:-1] + ("0" if val[-1] != "0" else "1")


async def _guard_request(scope: Scope | None, url: str, payload: Any) -> None:
    """The checks of one HTTP request of a security run, before it is built
    into a client call: limits, test cards, and the endpoint with its scheme."""
    await guard_send(scope, payload)
    scheme, host, port = _endpoint(url)
    await guard_connect(host, port, scope, scheme=scheme)


def clear_oauth_token_cache() -> None:
    """Drop every cached token (tests / credential rotation)."""
    _OAUTH_TOKENS.clear()


async def _oauth2_token(auth: dict, context: dict, security: Scope | None = None) -> str:
    """A valid access token for an ``oauth2_client_credentials`` auth block.

    Config keys: ``token_url`` (required), ``client_id``, ``client_secret``,
    ``scope`` (optional), ``auth_style`` — ``"basic"`` (default: HTTP Basic
    with id/secret, the PayPal shape) or ``"body"`` (credentials as form
    fields). Raises ``ValueError`` on any failure so ``run_http`` reports a
    request-build error instead of a stack trace.
    """
    import time

    import httpx

    token_url = str(_resolve(auth.get("token_url", ""), context)).strip()
    if not token_url.lower().startswith(("http://", "https://")):
        raise ValueError("oauth2_client_credentials auth needs a full token_url")
    client_id = str(_resolve(auth.get("client_id", ""), context))
    client_secret = str(_resolve(auth.get("client_secret", ""), context))
    scope = str(_resolve(auth.get("scope", ""), context)).strip()

    # inside a security run nothing is taken from outside the fence: the
    # token host is checked and dialled, never answered from the cache
    fenced = security is not None or security_scope.is_active()
    key = (token_url, client_id, scope)
    now = time.monotonic()
    cached = _OAUTH_TOKENS.get(key)
    if not fenced and cached and cached[1] - _OAUTH_REFRESH_MARGIN_S > now:
        return cached[0]

    data = {"grant_type": "client_credentials"}
    if scope:
        data["scope"] = scope
    basic_auth = None
    if str(auth.get("auth_style", "basic")) == "body":
        data["client_id"] = client_id
        data["client_secret"] = client_secret
    else:
        basic_auth = (client_id, client_secret)

    try:
        if fenced:
            await _guard_request(security, token_url, {"url": token_url})
            client_cm = scoped_client(security, timeout=_OAUTH_DEFAULT_TIMEOUT_S)
        else:
            client_cm = httpx.AsyncClient(timeout=_OAUTH_DEFAULT_TIMEOUT_S)
        async with client_cm as client:
            resp = await client.post(token_url, data=data, auth=basic_auth)
    except httpx.HTTPError as exc:
        raise ValueError(f"oauth2 token request failed: {type(exc).__name__}: {exc}") from exc
    if resp.status_code >= 400:
        raise ValueError(f"oauth2 token request failed: HTTP {resp.status_code}")
    try:
        payload = resp.json()
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError("oauth2 token response is not JSON") from exc
    access = payload.get("access_token")
    if not access:
        raise ValueError("oauth2 token response has no access_token")
    try:
        expires_in = float(payload.get("expires_in") or 300)
    except (TypeError, ValueError):
        expires_in = 300.0
    _OAUTH_TOKENS[key] = (str(access), now + expires_in)
    return str(access)


async def run_http(config: dict, context: dict, scope: Scope | None = None) -> HttpResult:
    """Perform the request described by ``config`` against ``context``.

    ``scope`` is the verified scope of a security run (ADR-0021). With one,
    or while a security run is active in this context, the request is checked
    and sent through :func:`scoped_client`. A refusal comes back as the
    result's ``error``; nothing is sent."""
    try:
        import httpx
    except ImportError:
        return HttpResult(False, None, error="httpx is not installed in this runtime")

    cfg = config or {}
    method = str(cfg.get("method", "GET")).upper()
    options = cfg.get("options") or {}

    try:
        url = str(_resolve(cfg.get("url", ""), context)).strip()
        if not url:
            return HttpResult(False, None, error="HTTP node has no URL")

        params = (
            _pairs(cfg.get("queryParameters"), context) if cfg.get("sendQueryParameters") else {}
        )
        # what the node itself asked for, before an authentication of the
        # query kind adds its parameter: this much is echoed (redacted by
        # parameter name wherever the echo is kept or shown)
        query_echo = dict(params)
        headers = _pairs(cfg.get("headers"), context) if cfg.get("sendHeaders") else {}
        auth_cfg = cfg.get("authentication") or {}
        if auth_cfg.get("type") == "oauth2_client_credentials":
            # async token exchange (cached) — cannot live in sync _build_auth
            headers["Authorization"] = f"Bearer {await _oauth2_token(auth_cfg, context, scope)}"
            auth = None
        else:
            auth = _build_auth(auth_cfg, headers, params, context)

        # the webhook_forgery technique (ADR-0021): send a wrong signature, so a
        # receiver that verifies it rejects the call. Gated upstream.
        if security_scope.is_active() and "webhook_forgery" in security_scope.current_attacks():
            _forge_signature(headers, cfg)

        content = data = json_body = None
        if cfg.get("sendBody"):
            content_type = cfg.get("contentType", "json")
            raw = _resolve(cfg.get("body", ""), context)
            if content_type == "json":
                if isinstance(raw, (dict, list)):
                    json_body = raw
                else:
                    text = str(raw).strip()
                    json_body = json.loads(text) if text else None
            elif content_type == "form":
                # a dict body flattens to provider bracket notation (Stripe);
                # otherwise the editor's explicit bodyParameters rows apply.
                if isinstance(raw, dict):
                    data = form_flatten(raw)
                else:
                    data = _pairs(cfg.get("bodyParameters"), context)
            else:  # raw
                content = str(raw)
    except ScopeError as exc:
        return HttpResult(False, None, error=str(exc))
    except (ValueError, json.JSONDecodeError) as exc:
        return HttpResult(False, None, error=f"request build failed: {exc}")

    try:
        timeout = (
            min(max(int(options.get("timeout_ms", DEFAULT_TIMEOUT_MS)), 1), MAX_TIMEOUT_MS) / 1000
        )
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_MS / 1000
    follow = options.get("followRedirects", True)
    verify = not options.get("ignoreSsl", False)

    request_info = {"method": method, "url": url, "headers": headers}
    if query_echo:
        request_info["query"] = query_echo
    if json_body is not None:
        request_info["body"] = json_body
    elif data is not None:
        request_info["body"] = data
    elif content is not None:
        request_info["body"] = content

    try:
        if scope is not None or security_scope.is_active():
            await _guard_request(
                scope,
                url,
                {
                    "url": url,
                    "params": params,
                    "headers": headers,
                    "body": request_info.get("body"),
                },
            )
            client_cm = scoped_client(scope, verify=verify, timeout=timeout)
        else:
            client_cm = httpx.AsyncClient(verify=verify, follow_redirects=follow, timeout=timeout)
        async with client_cm as client:
            resp = await client.request(
                method,
                url,
                params=params or None,
                headers=headers or None,
                json=json_body,
                data=data,
                content=content,
                auth=auth,
            )
    except ScopeError as exc:
        return HttpResult(False, None, request=request_info, error=str(exc))
    except httpx.TimeoutException:
        return HttpResult(
            False,
            None,
            request=request_info,
            error=f"request timed out after {int(timeout * 1000)} ms",
        )
    except httpx.HTTPError as exc:
        return HttpResult(False, None, request=request_info, error=f"{type(exc).__name__}: {exc}")

    response_format = options.get("responseFormat", "auto")
    if response_format == "text":
        body: Any = resp.text
    elif response_format == "json":
        try:
            body = resp.json()
        except (json.JSONDecodeError, ValueError):
            body = resp.text
    else:  # auto: parse by content-type
        body = _parse_body(resp.text, resp.headers.get("content-type"))

    response = {
        "status_code": resp.status_code,
        "headers": dict(resp.headers),
        "body": body,
    }
    return HttpResult(
        ok=resp.status_code < 400,
        status_code=resp.status_code,
        response=response,
        request=request_info,
        error=None if resp.status_code < 400 else f"HTTP {resp.status_code}",
    )
