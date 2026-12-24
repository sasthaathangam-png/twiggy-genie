"""Password hashing, DB-backed bearer tokens, and per-user context for MCP."""

import hashlib
import hmac
import secrets
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import TOKEN_TTL_DAYS
from app.db import get_db
from app.models import AuthToken, User

# Set by the ASGI middleware around /mcp so every MCP tool sees only its authenticated user
mcp_user_id_ctx: ContextVar[int | None] = ContextVar("mcp_user_id", default=None)

_PBKDF2_ITERATIONS = 120_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iters_str, salt, expected_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iters = int(iters_str)
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iters)
    return hmac.compare_digest(digest.hex(), expected_hex)


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def issue_token(db: Session, user_id: int) -> str:
    """Create a cryptographically random bearer token and store only its hash."""
    raw = f"twg_{secrets.token_urlsafe(32)}"
    expires_at = datetime.now(timezone.utc) + timedelta(days=TOKEN_TTL_DAYS)
    db.add(AuthToken(token_hash=hash_token(raw), user_id=user_id, expires_at=expires_at))
    db.commit()
    return raw


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def resolve_user_by_token(db: Session, raw_token: str | None) -> User | None:
    if not raw_token:
        return None
    token_hash = hash_token(raw_token.strip())
    record = db.scalar(select(AuthToken).where(AuthToken.token_hash == token_hash))
    if not record:
        return None
    if _ensure_aware(record.expires_at) <= datetime.now(timezone.utc):
        return None
    return db.get(User, record.user_id)


def extract_bearer_token(auth_header: str | None) -> str | None:
    if not auth_header:
        return None
    parts = auth_header.strip().split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
        return parts[1].strip()
    return None


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    raw = extract_bearer_token(request.headers.get("Authorization"))
    user = resolve_user_by_token(db, raw)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid bearer token.",
        )
    return user
