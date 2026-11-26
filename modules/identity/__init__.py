"""Identity information encryption, PAN validation, and duplicate detection.

Uses separate environment keys from biometric encryption:
- IDENTITY_ENCRYPTION_KEY: AES-GCM encryption/decryption of PAN and PAN name.
- IDENTITY_LOOKUP_KEY: HMAC-SHA256 for duplicate PAN detection.

Never logs PAN values, encryption keys, or decrypted identity data.
"""

import base64
import hashlib
import hmac
import os
import re

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from flask import current_app

PAN_PATTERN = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
PAN_PREFIX = "v1."
IDENTITY_AAD = b"CONNECT-identity-v1"


class IdentityConfigurationError(RuntimeError):
    """Raised when identity encryption is not configured."""


def _encryption_key():
    value = current_app.config.get("IDENTITY_ENCRYPTION_KEY") or os.getenv("IDENTITY_ENCRYPTION_KEY")
    if not value:
        raise IdentityConfigurationError(
            "IDENTITY_ENCRYPTION_KEY is missing. Configure it as a 32-byte URL-safe base64 value "
            "in the environment or .env file, then restart CONNECT."
        )
    try:
        key = base64.urlsafe_b64decode(value.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        raise IdentityConfigurationError("IDENTITY_ENCRYPTION_KEY must be URL-safe base64.")
    if len(key) != 32:
        raise IdentityConfigurationError("IDENTITY_ENCRYPTION_KEY must decode to exactly 32 bytes.")
    return key


def _lookup_key():
    value = current_app.config.get("IDENTITY_LOOKUP_KEY") or os.getenv("IDENTITY_LOOKUP_KEY")
    if not value:
        raise IdentityConfigurationError(
            "IDENTITY_LOOKUP_KEY is missing. Configure it for HMAC-SHA256 duplicate PAN detection "
            "in the environment or .env file, then restart CONNECT."
        )
    return value.encode("ascii")


def encrypt_identity_field(plaintext: str) -> str:
    """Encrypt a short identity field with AES-GCM. Returns 'v1.' + base64(nonce + ciphertext)."""
    key = _encryption_key()
    nonce = os.urandom(12)
    clear = plaintext.encode("utf-8")
    encrypted = AESGCM(key).encrypt(nonce, clear, IDENTITY_AAD)
    return PAN_PREFIX + base64.urlsafe_b64encode(nonce + encrypted).decode("ascii")


def decrypt_identity_field(token: str) -> str:
    """Decrypt an identity field. Raises ValueError if the token is invalid."""
    if not token or not token.startswith(PAN_PREFIX):
        raise ValueError("Identity field format is not supported.")
    blob = base64.urlsafe_b64decode(token[len(PAN_PREFIX):].encode("ascii"))
    if len(blob) < 29:
        raise ValueError("Identity field is corrupt.")
    clear = AESGCM(_encryption_key()).decrypt(blob[:12], blob[12:], IDENTITY_AAD)
    return clear.decode("utf-8")


def normalize_pan(pan: str) -> str:
    """Uppercase and strip a PAN number."""
    return (pan or "").strip().upper()


def is_valid_pan(pan: str) -> bool:
    """Validate PAN format ^[A-Z]{5}[0-9]{4}[A-Z]$."""
    return bool(pan) and PAN_PATTERN.match(pan) is not None


def pan_hash(pan_uppercase: str) -> str:
    """HMAC-SHA256 hash of an uppercase PAN for duplicate detection without plaintext storage."""
    return hmac.new(_lookup_key(), pan_uppercase.encode("utf-8"), hashlib.sha256).hexdigest()


def mask_pan(pan_uppercase: str) -> str:
    """Mask a PAN as *******123A (last 4 characters visible)."""
    pan = pan_uppercase or ""
    if len(pan) <= 4:
        return pan
    return "*" * (len(pan) - 4) + pan[-4:]


def validate_identity_configured():
    """Validate that both identity keys are configured. Call at startup.

    Skips validation during testing; individual test fixtures provide keys
    when encryption is exercised.
    """
    if current_app.config.get("TESTING"):
        return
    _encryption_key()
    _lookup_key()
