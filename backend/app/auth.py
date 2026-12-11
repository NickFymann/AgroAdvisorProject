"""Database-backed authentication for the local advisor API."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.db import Database


COOKIE_NAME = "agronom_session"
COOKIE_PATH = "/api"
SESSION_LIFETIME = timedelta(days=7)
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1

router = APIRouter(prefix="/api/auth", tags=["auth"])


@dataclass(frozen=True)
class AuthUser:
    id: UUID
    username: str


class LoginPayload(BaseModel):
    email: str | None = Field(default=None, min_length=3, max_length=254)
    username: str | None = Field(default=None, min_length=1, max_length=128)
    password: str = Field(min_length=1)


EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class RegisterPayload(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=1024)


def hash_password(password: str) -> str:
    """Hash a password with a per-user random salt using standard-library scrypt."""
    if not password:
        raise ValueError("password must not be empty")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt,
        n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    """Compare passwords without exposing timing differences in the digest."""
    try:
        algorithm, n, r, p, salt_hex, digest_hex = encoded.split("$")
        if (algorithm, int(n), int(r), int(p)) != (
            "scrypt", _SCRYPT_N, _SCRYPT_R, _SCRYPT_P
        ):
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        if len(salt) != 16 or len(expected) != 32:
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"), salt=salt,
            n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32,
        )
    except (TypeError, ValueError):
        return False
    return hmac.compare_digest(actual, expected)


def _database(request: Request) -> Database:
    return request.app.state.database


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _csrf_token(token: str) -> str:
    return hmac.new(token.encode("ascii"), b"agronom-csrf", hashlib.sha256).hexdigest()


def _normalized_email(value: str) -> str:
    email = value.strip().casefold()
    if not EMAIL_PATTERN.fullmatch(email):
        raise HTTPException(status_code=422, detail="Invalid email address")
    return email


def _set_session_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=int(SESSION_LIFETIME.total_seconds()),
        path=COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )


def _require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if not origin:
        raise HTTPException(status_code=403, detail="Origin required")
    try:
        parsed = urlsplit(origin)
        expected = request.url
        origin_port = parsed.port or (443 if parsed.scheme == "https" else 80)
        request_port = expected.port or (443 if expected.scheme == "https" else 80)
        valid = (
            parsed.scheme == expected.scheme
            and parsed.hostname == expected.hostname
            and origin_port == request_port
            and not parsed.username
            and not parsed.password
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(status_code=403, detail="Cross-origin request rejected")


async def current_user(request: Request) -> AuthUser:
    """Resolve the HttpOnly cookie against a live server session."""
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        token_hash = _token_hash(token)
    except UnicodeEncodeError:
        raise HTTPException(status_code=401, detail="Authentication required") from None
    async with (await _database(request).pool()).acquire() as connection:
        row = await connection.fetchrow(
            "SELECT u.id, u.username FROM auth_sessions AS s "
            "JOIN users AS u ON u.id = s.user_id "
            "WHERE s.token_hash = $1 AND s.expires_at > now()",
            token_hash,
        )
    if row is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return AuthUser(id=row["id"], username=row["username"])


async def require_csrf(
    request: Request, user: AuthUser = Depends(current_user)
) -> AuthUser:
    """Require the session-bound token for a state-changing API route."""
    token = request.cookies.get(COOKIE_NAME)
    supplied = request.headers.get("X-CSRF-Token", "")
    if (
        not token
        or not supplied.isascii()
        or not hmac.compare_digest(supplied, _csrf_token(token))
    ):
        raise HTTPException(status_code=403, detail="CSRF token required")
    return user


@router.post("/login")
async def login(payload: LoginPayload, request: Request, response: Response) -> dict:
    _require_same_origin(request)
    if payload.email is None and payload.username is None:
        raise HTTPException(status_code=422, detail="Email required")
    identifier = _normalized_email(payload.email) if payload.email is not None else payload.username
    database = _database(request)
    async with (await database.pool()).acquire() as connection:
        row = await connection.fetchrow(
            "SELECT id, username, password_hash FROM users WHERE email = $1 OR username = $1",
            identifier,
        )
    valid = row is not None and await asyncio.to_thread(
        verify_password, payload.password, row["password_hash"]
    )
    if not valid:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    token = secrets.token_urlsafe(32)
    async with (await database.pool()).acquire() as connection:
        async with connection.transaction():
            current_hash = await connection.fetchval(
                "SELECT password_hash FROM users WHERE id = $1 FOR SHARE",
                row["id"],
            )
            if current_hash is None or not hmac.compare_digest(
                current_hash, row["password_hash"]
            ):
                raise HTTPException(status_code=401, detail="Invalid credentials")
            await connection.execute(
                "INSERT INTO auth_sessions (token_hash, user_id, expires_at) "
                "VALUES ($1, $2, now() + $3::interval)",
                _token_hash(token), row["id"], SESSION_LIFETIME,
            )
    _set_session_cookie(response, request, token)
    return {"id": row["id"], "username": row["username"], "csrf_token": _csrf_token(token)}


@router.post("/register", status_code=201)
async def register(payload: RegisterPayload, request: Request, response: Response) -> dict:
    _require_same_origin(request)
    email = _normalized_email(payload.email)
    password_hash = await asyncio.to_thread(hash_password, payload.password)
    token = secrets.token_urlsafe(32)
    async with (await _database(request).pool()).acquire() as connection:
        async with connection.transaction():
            user_id = await connection.fetchval(
                "INSERT INTO users (username, email, password_hash) VALUES ($1, $1, $2) "
                "ON CONFLICT DO NOTHING RETURNING id",
                email, password_hash,
            )
            if user_id is None:
                raise HTTPException(status_code=409, detail="Email already registered")
            await connection.execute(
                "INSERT INTO auth_sessions (token_hash, user_id, expires_at) "
                "VALUES ($1, $2, now() + $3::interval)",
                _token_hash(token), user_id, SESSION_LIFETIME,
            )
    _set_session_cookie(response, request, token)
    return {"id": user_id, "username": email, "csrf_token": _csrf_token(token)}


@router.get("/me")
async def me(request: Request, user: AuthUser = Depends(current_user)) -> dict:
    token = request.cookies[COOKIE_NAME]
    return {"id": user.id, "username": user.username, "csrf_token": _csrf_token(token)}


@router.post("/logout", status_code=204)
async def logout(request: Request, user: AuthUser = Depends(require_csrf)) -> Response:
    token = request.cookies[COOKIE_NAME]
    async with (await _database(request).pool()).acquire() as connection:
        await connection.execute(
            "DELETE FROM auth_sessions WHERE token_hash = $1 AND user_id = $2",
            _token_hash(token), user.id,
        )
    response = Response(status_code=204)
    response.delete_cookie(
        key=COOKIE_NAME,
        path=COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )
    return response
