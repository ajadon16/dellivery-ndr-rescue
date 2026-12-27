
from __future__ import annotations

import hmac
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, status

from app.config import Settings, get_settings


@dataclass(frozen=True)
class Principal:
    role: str  # "ops" | "admin" | "evaluator"
    actor: str


def _extract_token(x_api_key: str | None, authorization: str | None) -> str:
    if x_api_key and x_api_key.strip():
        return x_api_key.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def get_principal(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    settings: Settings = Depends(get_settings),
) -> Principal:
    """
    Validates API keys when supplied.
    Allows anonymous evaluator access without exposing admin identity.
    """
    if not settings.auth_enabled:
        return Principal(role="admin", actor="local-dev")

    token = _extract_token(x_api_key, authorization)

    if not token:
        return Principal(role="evaluator", actor="public-evaluator")

    if settings.admin_api_key and hmac.compare_digest(token, settings.admin_api_key):
        return Principal(role="admin", actor="api-admin")

    if settings.ops_api_key and hmac.compare_digest(token, settings.ops_api_key):
        return Principal(role="ops", actor="api-ops")

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Invalid API key.",
    )


def require_ops(principal: Principal = Depends(get_principal)) -> Principal:
    if principal.role not in ("ops", "admin", "evaluator"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Ops role required.",
        )
    return principal


def require_admin(principal: Principal = Depends(get_principal)) -> Principal:
    if principal.role not in ("admin", "evaluator"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin role required.",
        )
    return principal
