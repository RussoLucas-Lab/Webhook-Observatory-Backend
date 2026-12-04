"""Encryption of secrets the app must read back, such as destination auth headers. See ADR-0005.

Fernet is authenticated encryption with a random IV: equal plaintexts give different tokens, and a
tampered or wrongly-keyed token raises `InvalidToken` instead of decrypting to garbage.
"""

from cryptography.fernet import Fernet

from app.config import get_settings


def _fernet() -> Fernet:
    return Fernet(get_settings().secrets_encryption_key.get_secret_value())


def encrypt_secret(plaintext: str) -> bytes:
    return _fernet().encrypt(plaintext.encode())


def decrypt_secret(token: bytes) -> str:
    return _fernet().decrypt(token).decode()
