"""Password hashing for the web login (standard library only).

Stored form (one line, safe in a .env file): pbkdf2_sha256:<iterations>:<salt hex>:<hash hex>
The server reads it from WEB_SIMPLE_PASSWORD_HASH; the installer writes it with `scripts/ph_setup.py set-password`.
"""
import hashlib
import hmac
import secrets

ALGO = "pbkdf2_sha256"
ITERATIONS = 600_000


def hash_password(password, iterations=ITERATIONS):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "%s:%d:%s:%s" % (ALGO, iterations, salt.hex(), dk.hex())


def is_hash(stored):
    return isinstance(stored, str) and stored.startswith(ALGO + ":") and stored.count(":") == 3


def verify_password(password, stored):
    """True when `password` matches the stored hash. Any malformed stored value simply fails."""
    try:
        algo, it, salt, want = stored.strip().split(":")
        if algo != ALGO:
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(it))
        return hmac.compare_digest(dk.hex(), want.lower())
    except Exception:
        return False


if __name__ == "__main__":
    h = hash_password("test")
    assert verify_password("test", h) and not verify_password("Test", h) and not verify_password("test", "garbage")
    print("ok", h[:24] + "...")
