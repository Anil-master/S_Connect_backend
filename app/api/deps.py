"""FastAPI dependencies: container access, authentication and role checks (Tech Spec 14.2)."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.container import Container
from app.core.errors import AppError, ErrorCode
from app.modules.auth.models import AccountStatus, Role
from app.modules.auth.service import AccessClaims

# One scheme for the whole API so Swagger shows a single "Authorize" entry.
bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    bearerFormat="JWT",
    description="Paste the `access_token` from POST /api/v1/auth/verify-otp (without `Bearer `).",
)


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


ContainerDep = Annotated[Container, Depends(get_container)]


async def current_claims(
    c: ContainerDep,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> AccessClaims:
    if creds is None:
        raise AppError(ErrorCode.UNAUTHORIZED, "Sign in required")
    claims = c.auth.decode_access(creds.credentials)
    # Suspension takes effect immediately even if the access token is still valid.
    user = await c.users.get(claims.user_id)
    if user is None or user.account_status is not AccountStatus.ACTIVE:
        raise AppError(ErrorCode.UNAUTHORIZED, "Account is not active")
    return claims


ClaimsDep = Annotated[AccessClaims, Depends(current_claims)]


def require_role(*roles: Role) -> Callable[[AccessClaims], Coroutine[Any, Any, AccessClaims]]:
    async def checker(claims: ClaimsDep) -> AccessClaims:
        if not (claims.roles & set(roles)) and Role.SUPER_ADMIN not in claims.roles:
            raise AppError(ErrorCode.FORBIDDEN, "You do not have permission for this action")
        return claims

    return checker
