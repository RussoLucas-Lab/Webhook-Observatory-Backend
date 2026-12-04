import pytest
from cryptography.fernet import Fernet, InvalidToken

from app.crypto import decrypt_secret, encrypt_secret

SECRET = "Bearer s3cr3t-value"  # noqa: S105  (fake)


def test_round_trip() -> None:
    assert decrypt_secret(encrypt_secret(SECRET)) == SECRET


def test_same_plaintext_encrypts_differently() -> None:
    assert encrypt_secret(SECRET) != encrypt_secret(SECRET)


def test_ciphertext_does_not_contain_the_plaintext() -> None:
    assert b"s3cr3t-value" not in encrypt_secret(SECRET)


def test_another_key_cannot_decrypt() -> None:
    token = Fernet(Fernet.generate_key()).encrypt(SECRET.encode())

    with pytest.raises(InvalidToken):
        decrypt_secret(token)
