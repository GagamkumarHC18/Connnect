"""Bank information encryption and masking.

Uses a dedicated BANK_ENCRYPTION_KEY (AES-GCM). This key is never reused from
identity, biometric, or Flask SECRET_KEY. Account numbers are never stored in
plaintext. Ciphertext is bound to the owning user and record via AAD.
"""

import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from flask import current_app

BANK_PREFIX = "v1."
AAD_PREFIX = b"CONNECT-bank-v1"


class BankConfigurationError(RuntimeError):
    """Raised when bank encryption is not configured."""


def _encryption_key():
    value = current_app.config.get("BANK_ENCRYPTION_KEY") or os.getenv("BANK_ENCRYPTION_KEY")
    if not value:
        raise BankConfigurationError(
            "BANK_ENCRYPTION_KEY is missing. Configure it as a 32-byte URL-safe base64 value "
            "in the environment or .env file, then restart CONNECT."
        )
    try:
        key = base64.urlsafe_b64decode(value.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        raise BankConfigurationError("BANK_ENCRYPTION_KEY must be URL-safe base64.")
    if len(key) != 32:
        raise BankConfigurationError("BANK_ENCRYPTION_KEY must decode to exactly 32 bytes.")
    return key


def _aad(user_id, record_id):
    return AAD_PREFIX + b":" + str(user_id).encode("ascii") + b":" + str(record_id).encode("ascii")


def encrypt_account_number(plaintext, user_id, record_id):
    """Encrypt an account number with AES-GCM. Returns 'v1.' + base64(nonce + ciphertext)."""
    key = _encryption_key()
    nonce = os.urandom(12)
    encrypted = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), _aad(user_id, record_id))
    return BANK_PREFIX + base64.urlsafe_b64encode(nonce + encrypted).decode("ascii")


def decrypt_account_number(token, user_id, record_id):
    """Decrypt an account number. Raises ValueError if the token is invalid or tampered."""
    if not token or not token.startswith(BANK_PREFIX):
        raise ValueError("Bank field format is not supported.")
    blob = base64.urlsafe_b64decode(token[len(BANK_PREFIX):].encode("ascii"))
    if len(blob) < 29:
        raise ValueError("Bank field is corrupt.")
    clear = AESGCM(_encryption_key()).decrypt(blob[:12], blob[12:], _aad(user_id, record_id))
    return clear.decode("utf-8")


def mask_account_number(plaintext):
    """Mask an account number as ********last4 (last four characters visible)."""
    digits = (plaintext or "").strip()
    if len(digits) <= 4:
        return "*" * len(digits)
    return "*" * (len(digits) - 4) + digits[-4:]


def validate_bank_configured():
    """Validate that the bank encryption key is configured. Call at startup.

    Skips validation during testing; individual test fixtures provide a key
    when encryption is exercised.
    """
    if current_app.config.get("TESTING"):
        return
    _encryption_key()