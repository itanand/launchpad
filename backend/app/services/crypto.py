"""Encryption at rest for secrets. Plaintext must never be logged or returned to clients."""

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings


class SecretDecryptionError(Exception):
    pass


def _fernet() -> Fernet:
    return Fernet(get_settings().secrets_encryption_key.encode("ascii"))


def encrypt(plaintext: str) -> bytes:
    return _fernet().encrypt(plaintext.encode("utf-8"))


def decrypt(ciphertext: bytes) -> str:
    try:
        return _fernet().decrypt(ciphertext).decode("utf-8")
    except InvalidToken:
        # Don't chain: the original exception can carry token bytes.
        raise SecretDecryptionError("Secret could not be decrypted (wrong key?)") from None
