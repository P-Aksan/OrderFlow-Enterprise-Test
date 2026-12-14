"""Authentication, password hashing, JWT tokens, authorization, and rate limiting."""
import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBearer,
    OAuth2PasswordBearer,
)
from sqlalchemy.orm import Session

from .config import settings
from .database import get_db
from . import models

bearer_scheme = HTTPBearer(auto_error=False)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/token", auto_error=False)

PASSWORD_ITERATIONS = 260_000


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def validate_password_strength(password: str) -> None:
    if len(password) < 8:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Password must be at least 8 characters long.",
        )
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Password must contain at least one letter and one number.",
        )


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PASSWORD_ITERATIONS,
    ).hex()
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored_hash: str | None) -> bool:
    if not stored_hash:
        return False
    try:
        algo, iter_str, salt, expected_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        actual_hex = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            iterations,
        ).hex()
        return hmac.compare_digest(actual_hex, expected_hex)
    except Exception:
        return False


def hash_otp(code: str, order_id: str, email: str) -> str:
    msg = f"{order_id.strip().upper()}:{email.strip().lower()}:{code.strip()}"
    return hmac.new(
        settings.jwt_secret.encode("utf-8"),
        msg.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def create_access_token(
    subject: str,
    role: str,
    customer_id: int | None,
    expires_minutes: int | None = None,
    extra_claims: dict[str, Any] | None = None,
) -> tuple[str, str, datetime]:
    now = datetime.now(timezone.utc)
    exp_dt = now + timedelta(
        minutes=expires_minutes or settings.auth_token_expire_minutes
    )
    jti = secrets.token_hex(16)
    header = {"alg": "HS256", "typ": "JWT"}
    payload: dict[str, Any] = {
        "sub": subject,
        "role": role,
        "cid": customer_id,
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(exp_dt.timestamp()),
    }
    if extra_claims:
        payload.update(extra_claims)

    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode())
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(
        settings.jwt_secret.encode("utf-8"), signing_input, hashlib.sha256
    ).digest()
    token = f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"
    return token, jti, exp_dt.replace(tzinfo=None)


class _TokenExpiredError(Exception):
    pass


def _normalize_bearer_token(raw_token: str) -> str:
    token = raw_token.strip().strip('"').strip("'")
    if token.lower().startswith("bearer "):
        token = token[7:].strip().strip('"').strip("'")
    return token


def decode_access_token(token: str) -> dict[str, Any]:
    cleaned = _normalize_bearer_token(token)
    try:
        parts = cleaned.split(".")
        if len(parts) != 3:
            raise ValueError("Malformed token")
        header_b64, payload_b64, sig_b64 = parts
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = hmac.new(
            settings.jwt_secret.encode("utf-8"), signing_input, hashlib.sha256
        ).digest()
        actual_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, actual_sig):
            raise ValueError("Invalid token signature")
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            raise _TokenExpiredError("Token expired")
        return payload
    except _TokenExpiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token has expired. Please sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def is_token_revoked(db: Session, jti: str | None) -> bool:
    if not jti:
        return True
    return (
        db.query(models.RevokedToken.id)
        .filter(models.RevokedToken.jti == jti)
        .first()
        is not None
    )


def revoke_token(db: Session, jti: str, expires_at: datetime) -> None:
    if is_token_revoked(db, jti):
        return
    db.add(
        models.RevokedToken(
            jti=jti,
            expires_at=expires_at,
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    )
    db.commit()


def get_optional_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    oauth2_token: str | None = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> dict[str, Any] | None:
    raw_token = credentials.credentials if credentials else oauth2_token
    if not raw_token:
        return None
    payload = decode_access_token(raw_token)
    if is_token_revoked(db, payload.get("jti")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session has been logged out.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload


def require_authenticated_user(
    user: dict[str, Any] | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> models.Customer:
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    customer = None
    if user.get("cid") is not None:
        customer = (
            db.query(models.Customer)
            .filter(models.Customer.id == user["cid"])
            .first()
        )
    elif user.get("sub"):
        customer = (
            db.query(models.Customer)
            .filter(models.Customer.email == user["sub"])
            .first()
        )
    if not customer or not customer.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account not found or inactive.",
        )
    return customer


def require_admin(
    request: Request,
    user: dict[str, Any] | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    # Optional API key support for internal scripts/Airflow
    api_key = request.headers.get("X-Admin-Key", "").strip()
    if settings.admin_api_key and api_key and hmac.compare_digest(
        api_key, settings.admin_api_key
    ):
        return {"sub": settings.admin_email or "admin-api-key", "role": "ADMIN"}

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if user.get("role") != "ADMIN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator privileges required.",
        )
    # If backed by a DB customer record, verify active status
    if user.get("cid"):
        admin_row = (
            db.query(models.Customer)
            .filter(models.Customer.id == user["cid"], models.Customer.is_active.is_(True))
            .first()
        )
        if not admin_row or admin_row.role != "ADMIN":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Administrator privileges required.",
            )
    return user


class SlidingWindowRateLimiter:
    """In-memory per-key sliding window rate limiter for abuse protection."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(
        self,
        key: str,
        max_requests: int | None = None,
        window_seconds: int | None = None,
    ) -> None:
        limit = max_requests or settings.rate_limit_requests
        window = window_seconds or settings.rate_limit_window_seconds
        now = time.monotonic()
        cutoff = now - window
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(window - (now - bucket[0])))
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many requests. Please wait before trying again.",
                    headers={"Retry-After": str(retry_after)},
                )
            bucket.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


rate_limiter = SlidingWindowRateLimiter()


def enforce_rate_limit(scope: str, max_requests: int = 20, window_seconds: int = 60):
    def _dep(request: Request) -> None:
        client_ip = request.client.host if request.client else "unknown"
        rate_limiter.check(
            f"{scope}:{client_ip}",
            max_requests=max_requests,
            window_seconds=window_seconds,
        )

    return _dep
