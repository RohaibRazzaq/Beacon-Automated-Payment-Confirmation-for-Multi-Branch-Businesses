"""Password hashing, session token helpers, and CSRF token verification."""

import hashlib
import hmac
import secrets

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_SCRYPT_SALT_BYTES = 16


def hash_password(password: str) -> str:
    """Hash a plaintext password using stdlib scrypt with a random 16-byte salt."""
    if not password:
        raise ValueError("Password must not be empty.")
    salt = secrets.token_bytes(_SCRYPT_SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored scrypt hash in constant time."""
    if not password or not stored_hash:
        return False
    try:
        parts = stored_hash.split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected_digest = bytes.fromhex(parts[5])
        computed_digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected_digest),
        )
        return hmac.compare_digest(computed_digest, expected_digest)
    except (ValueError, TypeError):
        return False


def generate_session_token() -> str:
    """Generate a high-entropy opaque session cookie token."""
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    """Return the SHA-256 hex digest of an opaque session token for DB storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_csrf_token(session_token_hash: str, secret: str) -> str:
    """Derive a per-session CSRF token bound via HMAC-SHA256."""
    return hmac.new(
        secret.encode("utf-8"),
        f"csrf:{session_token_hash}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_csrf_token(
    session_token_hash: str, secret: str, submitted: str | None
) -> bool:
    """Verify a submitted CSRF token in constant time."""
    if not submitted or not isinstance(submitted, str):
        return False
    expected = generate_csrf_token(session_token_hash, secret)
    return hmac.compare_digest(submitted, expected)
