"""Single-owner authentication.

VANTYX is a private tool with exactly one user, so there is no user table: the owner
signs in with OWNER_PASSWORD and receives a signed, expiring token.

- Production without OWNER_PASSWORD refuses every private request (fails closed).
- Development without OWNER_PASSWORD stays open, so local work and tests need no login.
"""

import base64
import hashlib
import hmac
import re
import time
from typing import Optional

from fastapi import HTTPException, Request, status

from app.core.config import settings

SESSION_SCOPE = "session"
MEDIA_SCOPE = "media"
SESSION_TTL_SECONDS = 30 * 24 * 3600
MIN_PRODUCTION_PASSWORD_LENGTH = 12

_PREFIX = settings.API_V1_PREFIX

# Reached without a session: probes, sign-in, and redirects arriving from Google / Meta.
# The OAuth callbacks validate their own `state`.
_PUBLIC_PATHS = {
    ("GET", f"{_PREFIX}/health"),
    ("GET", f"{_PREFIX}/health/ready"),
    ("GET", f"{_PREFIX}/auth/status"),
    ("POST", f"{_PREFIX}/auth/login"),
    ("GET", f"{_PREFIX}/distribution/oauth/callback"),
    ("GET", f"{_PREFIX}/channels/instagram/callback"),
    ("GET", f"{_PREFIX}/discovery/creators/oauth/callback"),
}
_CRON_PATH = f"{_PREFIX}/distribution/publish-due"
_MEDIA_PATH = re.compile(rf"^{re.escape(_PREFIX)}/production/jobs/\d+/(stream|download|thumbnail)$")


def is_auth_required() -> bool:
    return bool(settings.OWNER_PASSWORD) or settings.is_production


def _signature(payload: str) -> str:
    # The password is part of the key, so changing it signs every old session out.
    key = hashlib.sha256(f"{settings.SECRET_KEY}|{settings.OWNER_PASSWORD}".encode()).digest()
    digest = hmac.new(key, payload.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def create_token(scope: str, ttl_seconds: int) -> str:
    payload = f"{scope}.{int(time.time()) + ttl_seconds}"
    return f"{payload}.{_signature(payload)}"


def read_token(token: Optional[str]) -> Optional[str]:
    """Return the token's scope when it is authentic and unexpired, else None."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        return None
    scope, expires, signature = parts
    if not hmac.compare_digest(signature.encode(), _signature(f"{scope}.{expires}").encode()):
        return None
    return scope if expires.isdigit() and int(expires) > time.time() else None


def verify_password(candidate: str) -> bool:
    expected = settings.OWNER_PASSWORD
    return bool(expected) and hmac.compare_digest(candidate.encode(), expected.encode())


def configuration_problem() -> Optional[str]:
    """Explain why nobody can sign in, or None when the setup is usable."""
    if not settings.is_production:
        return None
    if len(settings.OWNER_PASSWORD) < MIN_PRODUCTION_PASSWORD_LENGTH:
        return (
            "Set OWNER_PASSWORD on the server to at least "
            f"{MIN_PRODUCTION_PASSWORD_LENGTH} characters to use VANTYX."
        )
    from app.core.security import is_production_safe_key

    if not is_production_safe_key(settings.SECRET_KEY):
        return "Set SECRET_KEY on the server to a random value of at least 32 characters."
    return None


def _has_valid_cron_secret(request: Request) -> bool:
    provided = request.headers.get("X-Cron-Secret") or request.query_params.get("secret") or ""
    return bool(settings.CRON_SECRET) and hmac.compare_digest(
        provided.encode(), settings.CRON_SECRET.encode()
    )


async def require_owner(request: Request) -> None:
    """Router-wide dependency protecting every API route that is not explicitly public."""
    if not is_auth_required():
        return
    path = request.url.path.rstrip("/")
    if (request.method, path) in _PUBLIC_PATHS:
        return
    if path == _CRON_PATH and _has_valid_cron_secret(request):
        return

    problem = configuration_problem()
    if problem:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=problem)

    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer ") and read_token(header[7:]) == SESSION_SCOPE:
        return
    # <img> and <video> cannot send headers, so media accepts a narrower token in the URL.
    if (
        request.method in ("GET", "HEAD")
        and _MEDIA_PATH.match(path)
        and read_token(request.query_params.get("token")) == MEDIA_SCOPE
    ):
        return
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sign in to continue.")
