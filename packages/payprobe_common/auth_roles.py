"""Role checks on top of a service's auth gate, kept once for every service.

Each service's ``require_auth`` verifies the bearer and stores the claims on
``request.state.auth``. The functions here decide what those claims may do.
They were written for agent-hub (ADR-0010) and moved here on 2026-12-26
(ADR-0021 phase 0) so the orchestrator can use the same rule.

Claim kinds the platform issues:

* ``dev``     no auth configured in a dev ``PAYPROBE_ENV``.
* ``static``  the static ``API_TOKEN`` bearer (service to service).
* ``svc``     a JWT a platform service minted for itself.
* ``act``     an on-behalf-of JWT agent-hub minted for one heartbeat. It
              carries the invoking user's ``roles``, so it must never count
              as that user being present.
* user        a JWT from auth-service with ``roles``.

This module imports FastAPI. Only the services import it; the worker and
the rest of ``payprobe_common`` do not, so the package itself still declares
no dependency on it.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request, status


def require_roles(
    request: Request, roles: list[str] | set[str], *, human: bool = False
) -> dict[str, Any]:
    """Return the caller's claims if they carry one of ``roles``.

    Dev mode, the static service bearer and minted service JWTs (``svc``)
    pass (the trust model of the material endpoints in scenario-service),
    except where ``human`` is set: deciding an approval, reverting a
    heartbeat and pausing the hub are a person's act, so a service credential
    and an on-behalf-of token (``act``) are 403 there. A user JWT must carry
    an intersecting ``roles`` claim."""
    claims = getattr(request.state, "auth", None) or {}
    if claims.get("dev"):
        return claims
    if claims.get("static") or claims.get("svc"):
        if human:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "this is a human's act: a user token with one of roles "
                f"{', '.join(sorted(roles))} is required, not a service credential",
            )
        return claims
    if human and claims.get("act"):
        # agent-hub refuses these at its own door; the other services accept
        # them for an agent's reads and journalled writes, never for this
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "this is a human's act: an agent's on-behalf-of token cannot do it",
        )
    have = set(claims.get("roles") or [])
    if have & set(roles):
        return claims
    raise HTTPException(
        status.HTTP_403_FORBIDDEN, f"requires one of roles: {', '.join(sorted(roles))}"
    )


def caller_sub(request: Request) -> str:
    claims = getattr(request.state, "auth", None) or {}
    return str(claims.get("sub") or "anonymous")
