import asyncio
import socket
from ipaddress import ip_address
from typing import Any

import pytest

from app import url_safety
from app.url_safety import (
    UrlRejected,
    check_url_syntax,
    is_public_ip,
    resolve_host,
    validate_destination_url,
)

PORTS = frozenset({80, 443, 8080, 8443})
PUBLIC = "93.184.215.14"
DNS = {
    "hooks.example.com": [PUBLIC],
    "internal.example.com": ["10.1.2.3"],
    "mixed.example.com": [PUBLIC, "10.0.0.7"],
}


@pytest.fixture
def fake_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str, port: int) -> list[Any]:
        if host not in DNS:
            raise UrlRejected("host_not_resolvable")
        return [ip_address(address) for address in DNS[host]]

    monkeypatch.setattr(url_safety, "resolve_host", resolve)


async def validate(url: str, *, allow_private: bool = False) -> None:
    await validate_destination_url(url, allow_private=allow_private, allowed_ports=PORTS)


async def rejection(url: str, *, allow_private: bool = False) -> str:
    with pytest.raises(UrlRejected) as error:
        await validate(url, allow_private=allow_private)
    return error.value.reason


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("ftp://hooks.example.com/x", "scheme_not_allowed"),
        ("file:///etc/passwd", "scheme_not_allowed"),
        ("gopher://hooks.example.com", "scheme_not_allowed"),
        ("hooks.example.com/x", "scheme_not_allowed"),
        ("hooks.example.com:8080/x", "scheme_not_allowed"),
        ("https:///x", "host_missing"),
        ("http:/x", "host_missing"),
        ("https://user:pass@hooks.example.com/x", "userinfo_not_allowed"),
        ("https://user@hooks.example.com/x", "userinfo_not_allowed"),
        ("https://@hooks.example.com/x", "userinfo_not_allowed"),
        ("https://hooks.example.com/x#frag", "fragment_not_allowed"),
        ("https://hooks.example.com/x#", "fragment_not_allowed"),
        ("https://hooks.example.com/a b", "invalid_characters"),
        (" https://hooks.example.com/", "invalid_characters"),
        ("https://hooks.exa\tmple.com/", "invalid_characters"),
        ("https://hooks.example.com/\r\nX: y", "invalid_characters"),
        ("https://hooks.example.com/\x00", "invalid_characters"),
        ("https://hooks.example.com/\ud800", "invalid_characters"),
        ("https://[::1/", "invalid_url"),
        ("https://hooks.example.com:99999/", "invalid_url"),
        ("https://hooks.example.com:http/", "invalid_url"),
        ("https://hooks.example.com/" + "a" * 2023, "url_too_long"),
        ("https://hooks.example.com:22/x", "port_not_allowed"),
        ("http://hooks.example.com:6379/", "port_not_allowed"),
        ("http://hooks.example.com:0/", "port_not_allowed"),
    ],
)
def test_syntax_rejections(url: str, reason: str) -> None:
    with pytest.raises(UrlRejected) as error:
        check_url_syntax(url, PORTS)

    assert error.value.reason == reason


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.example.com/x",
        "HTTPS://hooks.example.com/x?a=1&b=2",
        "https://hooks.example.com:8443/x",
        "http://hooks.example.com:/x",
        "http://[2606:2800:21f:cb07:6820:80da:af6b:8b2c]:8080/",
        "https://hooks.example.com/" + "a" * 2022,
    ],
)
def test_syntax_accepted(url: str) -> None:
    check_url_syntax(url, PORTS)


def test_default_port_must_be_in_the_list() -> None:
    with pytest.raises(UrlRejected, match="port"):
        check_url_syntax("http://hooks.example.com/", frozenset({443}))


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.10",
        "100.64.0.1",
        "169.254.169.254",
        "0.0.0.0",  # noqa: S104
        "224.0.0.1",
        "240.0.0.1",
        "255.255.255.255",
        "::",
        "::1",
        "fd00::1",
        "fe80::1",
        "fe80::1%eth0",
        "ff02::1",
        "64:ff9b::7f00:1",
        "2002:7f00:1::",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
    ],
)
def test_non_public_addresses(address: str) -> None:
    assert not is_public_ip(ip_address(address))


@pytest.mark.parametrize(
    "address", [PUBLIC, "2606:2800:21f:cb07:6820:80da:af6b:8b2c", f"::ffff:{PUBLIC}"]
)
def test_public_addresses(address: str) -> None:
    assert is_public_ip(ip_address(address))


async def test_public_host_is_accepted(fake_dns: None) -> None:
    await validate("https://hooks.example.com/orders")


@pytest.mark.parametrize(
    ("host", "reason"),
    [
        ("internal.example.com", "non_public_address"),
        ("mixed.example.com", "non_public_address"),
        ("does-not-exist.example.com", "host_not_resolvable"),
    ],
)
async def test_resolution_rejections(fake_dns: None, host: str, reason: str) -> None:
    with pytest.raises(UrlRejected) as error:
        await validate(f"https://{host}/")

    assert error.value.reason == reason
    assert "10." not in str(error.value)
    assert host not in str(error.value)


async def test_private_flag_skips_only_resolution(fake_dns: None) -> None:
    await validate("http://does-not-exist:8080/", allow_private=True)
    await validate("http://127.0.0.1:8080/", allow_private=True)

    assert await rejection("ftp://httpbin/", allow_private=True) == "scheme_not_allowed"
    assert await rejection("http://u:p@httpbin/", allow_private=True) == "userinfo_not_allowed"
    assert await rejection("http://httpbin:6379/", allow_private=True) == "port_not_allowed"


@pytest.mark.parametrize("failure", [socket.gaierror("no such host"), UnicodeError("bad label")])
async def test_resolver_errors_become_rejections(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    async def getaddrinfo(*args: Any, **kwargs: Any) -> list[Any]:
        raise failure

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)

    with pytest.raises(UrlRejected) as error:
        await resolve_host("hooks.example.com", 443)

    assert error.value.reason == "host_not_resolvable"


@pytest.mark.parametrize("delay", [10, 0])
async def test_timeout_and_empty_answer_are_rejections(
    monkeypatch: pytest.MonkeyPatch, delay: float
) -> None:
    async def getaddrinfo(*args: Any, **kwargs: Any) -> list[Any]:
        await asyncio.sleep(delay)
        return []

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(url_safety, "DNS_TIMEOUT_SECONDS", 0.01)

    with pytest.raises(UrlRejected) as error:
        await resolve_host("hooks.example.com", 443)

    assert error.value.reason == "host_not_resolvable"


@pytest.mark.parametrize(
    "url",
    [
        "http://2130706433/",
        "http://0x7f.0.0.1/",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
    ],
)
async def test_ip_literals_with_the_real_resolver(url: str) -> None:
    """No network needed. Which reason applies depends on the platform's resolver."""
    assert await rejection(url) in {"non_public_address", "host_not_resolvable"}
