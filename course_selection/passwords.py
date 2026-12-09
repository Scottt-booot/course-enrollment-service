"""Salted verifiers for local accounts. Synthetic accounts use a disabled marker."""

import hashlib
import hmac
import secrets

_ITERATIONS = 600_000
DISABLED_PASSWORD = "disabled"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, verifier: str) -> bool:
    if verifier == DISABLED_PASSWORD:
        return False
    try:
        algorithm, iterations, salt_hex, expected_hex = verifier.split("$")
        if algorithm != "pbkdf2_sha256" or int(iterations) != _ITERATIONS:
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(expected_hex)
        if len(salt) != 16 or len(expected) != 32:
            return False
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return hmac.compare_digest(digest, expected)
