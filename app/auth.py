import secrets
import time

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_ph = PasswordHasher()
_DUMMY = _ph.hash("spark-dummy-password")  # burned on unknown usernames so timing doesn't reveal them


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(hashed: str, password: str) -> bool:
    try:
        return _ph.verify(hashed, password)
    except (VerificationError, InvalidHashError):
        return False


def burn_time(password: str) -> None:
    verify_password(_DUMMY, password)


# --- minimal in-memory login throttle: 5 failures / 5 minutes per client address ---
_WINDOW, _MAX = 300, 5
_fails: dict[str, list[float]] = {}


def too_many_attempts(ip: str) -> bool:
    now = time.time()
    recent = [t for t in _fails.get(ip, []) if now - t < _WINDOW]
    _fails[ip] = recent
    return len(recent) >= _MAX


def record_failure(ip: str) -> None:
    _fails.setdefault(ip, []).append(time.time())


def clear_failures(ip: str) -> None:
    _fails.pop(ip, None)


def csrf_token(request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


def fingerprint(password_hash: str) -> str:
    """Stored in the session cookie. Changing the password changes this, which signs out every other session."""
    import hashlib
    return hashlib.sha256(password_hash.encode()).hexdigest()[:24]
