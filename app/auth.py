"""Who is calling. With AUTH=supabase every request carries a Supabase access token
(`Authorization: Bearer ...`). Its app_metadata holds the user's department and whether
they are an admin; only a project admin can change app_metadata, users can't. Postgres
row-level security then decides which documents each caller sees (app/db.py).

AUTH=none (the default) keeps the API open: every caller sees every document.
DEMO=true replaces both with the public demo's pick-a-user sign-in (app/demo.py)."""

import asyncio
from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import Header, HTTPException

from app.config import get_settings


@dataclass(frozen=True)
class Caller:
    department: str | None = None
    admin: bool = False
    user_id: str | None = None


EVERYONE = Caller(admin=True)  # AUTH=none, scripts and evaluation: no restrictions


@lru_cache
def _signing_keys(supabase_url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(f"{supabase_url}/auth/v1/.well-known/jwks.json")


def verify(token: str) -> dict:
    """Checks the signature, expiry and audience. Current Supabase projects sign with an
    asymmetric key published at the project URL; older ones share an HS256 secret."""
    settings = get_settings()
    url = settings.supabase_url.rstrip("/")
    if url:
        key = _signing_keys(url).get_signing_key_from_jwt(token).key
        return jwt.decode(
            token,
            key,
            algorithms=["ES256", "RS256"],
            audience="authenticated",
            issuer=f"{url}/auth/v1",
        )
    if settings.supabase_jwt_secret:
        return jwt.decode(
            token, settings.supabase_jwt_secret, algorithms=["HS256"], audience="authenticated"
        )
    raise RuntimeError("AUTH=supabase needs SUPABASE_URL or SUPABASE_JWT_SECRET")


def caller_from_claims(claims: dict) -> Caller:
    meta = claims.get("app_metadata") or {}
    return Caller(
        department=meta.get("department") or None,
        admin=meta.get("role") == "admin",
        user_id=claims.get("sub"),
    )


async def current_caller(
    authorization: str | None = Header(default=None),
    x_demo_user: str | None = Header(default=None),
) -> Caller:
    if get_settings().demo:
        from app.demo import caller_for  # app.demo imports Caller from here

        return caller_for(x_demo_user)
    if get_settings().auth == "none":
        return EVERYONE
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Sign in first", headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = await asyncio.to_thread(verify, token)  # may fetch the public keys once
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "Invalid or expired token") from exc
    return caller_from_claims(claims)
