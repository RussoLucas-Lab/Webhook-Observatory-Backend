import re

from app.endpoints.tokens import generate_token, hash_token, token_prefix


def test_token_is_long_and_url_safe() -> None:
    assert re.fullmatch(r"[A-Za-z0-9_-]{43,}", generate_token())


def test_tokens_differ() -> None:
    assert generate_token() != generate_token()


def test_hash_is_hex_sha256() -> None:
    # FIPS 180-2 test vector for "abc".
    assert hash_token("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_prefix_is_the_first_eight_characters() -> None:
    assert token_prefix("abcdefghijklmnop") == "abcdefgh"
