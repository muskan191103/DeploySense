"""GitHub OAuth, encrypted token storage, and signed browser sessions."""
import base64
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from cryptography.fernet import Fernet, InvalidToken
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from fastapi import HTTPException, Request
from app.core.config import settings

SESSION_COOKIE = "deploysense_session"
STATE_COOKIE = "deploysense_oauth_state"

def _serializer(salt: str):
    if not settings.session_secret:
        raise RuntimeError("SESSION_SECRET must be configured")
    return URLSafeTimedSerializer(settings.session_secret, salt=salt)

def create_state() -> str:
    return _serializer("github-oauth-state").dumps(secrets.token_urlsafe(32))

def validate_state(value: str | None) -> bool:
    if not value:
        return False
    try:
        _serializer("github-oauth-state").loads(value, max_age=600)
        return True
    except (BadSignature, SignatureExpired):
        return False

def create_session(account_id: int) -> str:
    return _serializer("browser-session").dumps({"account_id": account_id})

def session_account_id(request: Request) -> int | None:
    value = request.cookies.get(SESSION_COOKIE)
    if not value:
        return None
    try:
        data = _serializer("browser-session").loads(value, max_age=60 * 60 * 24 * 14)
        return int(data["account_id"])
    except (BadSignature, SignatureExpired, KeyError, TypeError, ValueError):
        return None

def _fernet() -> Fernet:
    key = settings.token_encryption_key
    if not key:
        raise RuntimeError("TOKEN_ENCRYPTION_KEY must be configured")
    # Accept a Fernet key, or deterministically derive one from a high-entropy secret.
    try:
        return Fernet(key.encode())
    except Exception:
        derived = base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest())
        return Fernet(derived)

def encrypt_token(token: str) -> str:
    return _fernet().encrypt(token.encode()).decode()

def decrypt_token(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken as exc:
        raise RuntimeError("Stored GitHub token cannot be decrypted. Check TOKEN_ENCRYPTION_KEY.") from exc
