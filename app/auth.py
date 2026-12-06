from datetime import datetime, timedelta
from typing import Optional, Dict
import hashlib
import hmac
import secrets
from itsdangerous import URLSafeTimedSerializer
from fastapi import Request, HTTPException, status
from fastapi.responses import RedirectResponse

from ._path import get_user_data_dir, ensure_user_data_dir


def _load_or_create_secret_key() -> str:
    """Load the persistent signing key from the user data directory.

    Generates a random 64-char hex key on first launch and persists it
    so that existing sessions stay valid across restarts.
    """
    key_path = get_user_data_dir() / "secret.key"
    if key_path.exists():
        try:
            return key_path.read_text(encoding="utf-8").strip()
        except OSError:
            pass
    ensure_user_data_dir()
    key = secrets.token_hex(32)
    try:
        key_path.write_text(key, encoding="utf-8")
    except OSError:
        # Fall back to an in-memory key if the directory is not writable.
        print("[auth] WARNING: cannot persist secret.key, using ephemeral key")
    return key


serializer = URLSafeTimedSerializer(_load_or_create_secret_key())

def verify_password(plain_password: str, hashed_password: str) -> bool:
    if not plain_password or not hashed_password:
        return False
    try:
        algorithm, salt, stored_hash = hashed_password.split('$')
        if algorithm != 'sha256':
            return False
        computed_hash = hashlib.pbkdf2_hmac('sha256', plain_password.encode(), salt.encode(), 100000, dklen=64).hex()
        return hmac.compare_digest(computed_hash, stored_hash)
    except:
        return False

def get_password_hash(password: str) -> str:
    salt = secrets.token_urlsafe(16)
    hash_obj = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 100000, dklen=64)
    return f"sha256${salt}${hash_obj.hex()}"

# Readable character set for generated random passwords. Ambiguous chars
# (O/0, l/1/I) are removed so the recipient can read and type them safely.
_RANDOM_PASSWORD_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"

def generate_random_password(length: int = 10) -> str:
    """Return a cryptographically random, human-typeable password."""
    return "".join(secrets.choice(_RANDOM_PASSWORD_ALPHABET) for _ in range(length))

# Paths that must stay accessible even when must_change_password is True.
# The middleware redirects every other request to /change-password.
FORCE_CHANGE_PASSWORD_WHITELIST = {
    "/change-password",
    "/logout",
    "/favicon.ico",
}
FORCE_CHANGE_PASSWORD_WHITELIST_PREFIXES = ("/static",)

def create_session_data(user_id: int, username: str, role: str) -> str:
    data = {"user_id": user_id, "username": username, "role": role, "timestamp": datetime.now().isoformat()}
    return serializer.dumps(data)

def decode_session_data(session_data: str) -> Optional[Dict]:
    try:
        data = serializer.loads(session_data, max_age=600)
        return data
    except:
        return None

async def get_current_user(request: Request) -> Optional[Dict]:
    session_data = request.cookies.get("parking_session")
    if not session_data:
        return None
    return decode_session_data(session_data)

async def require_login(request: Request) -> Dict:
    user = await get_current_user(request)
    if not user:
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/login"})
    return user

async def require_role(request: Request, *roles: str) -> Dict:
    user = await get_current_user(request)
    if not user:
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/login"})
    if user["role"] not in roles:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="权限不足")
    return user

def set_session_cookie(response: RedirectResponse, user_id: int, username: str, role: str) -> RedirectResponse:
    session_data = create_session_data(user_id, username, role)
    response.set_cookie(
        key="parking_session",
        value=session_data,
        httponly=True,
        samesite="lax",
        secure=False
    )
    return response

def clear_session_cookie(response: RedirectResponse) -> RedirectResponse:
    response.delete_cookie(key="parking_session")
    return response
