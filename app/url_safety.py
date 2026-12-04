"""SSRF checks for outbound URLs. See ADR-0006 and `docs/security.md`.

Shared by the API (when a destination is saved) and the worker (before every attempt).
"""

import asyncio
import socket
import unicodedata
from ipaddress import IPv4Address, IPv6Address, ip_address
from urllib.parse import SplitResult, urlsplit

MAX_URL_LENGTH = 2048
DNS_TIMEOUT_SECONDS = 3.0

_DEFAULT_PORTS = {"http": 80, "https": 443}

# Fixed texts: they reach API clients, so they never hold the URL or a resolved address.
_MESSAGES = {
    "url_too_long": f"URL must be at most {MAX_URL_LENGTH} characters",
    "invalid_characters": "URL must not contain whitespace or control characters",
    "invalid_url": "URL is not valid",
    "scheme_not_allowed": "URL scheme must be http or https",
    "host_missing": "URL must have a host",
    "userinfo_not_allowed": "URL must not contain user info",
    "fragment_not_allowed": "URL must not contain a fragment",
    "port_not_allowed": "URL port is not allowed",
    "host_not_resolvable": "host could not be resolved",
    "non_public_address": "host resolves to a non-public address",
}


class UrlRejected(ValueError):
    """`reason` is a short code, safe to log. `message` is safe to return to the client."""

    def __init__(self, reason: str) -> None:
        super().__init__(_MESSAGES[reason])
        self.reason = reason
        self.message = _MESSAGES[reason]


def check_url_syntax(url: str, allowed_ports: frozenset[int]) -> SplitResult:
    """The rules that need no network: length, characters, scheme, host, user info, port."""
    if len(url) > MAX_URL_LENGTH:
        raise UrlRejected("url_too_long")
    # Checked on the raw string: `urlsplit` silently drops tabs and newlines.
    # Cc: control characters. Cs: lone surrogates, which cannot be encoded.
    if any(char.isspace() or unicodedata.category(char) in ("Cc", "Cs") for char in url):
        raise UrlRejected("invalid_characters")
    try:
        parts = urlsplit(url)
        port = parts.port
    # `from None`: the library's message quotes parts of the URL.
    except ValueError:
        raise UrlRejected("invalid_url") from None
    if parts.scheme not in _DEFAULT_PORTS:
        raise UrlRejected("scheme_not_allowed")
    if not parts.hostname:
        raise UrlRejected("host_missing")
    if "@" in parts.netloc:
        raise UrlRejected("userinfo_not_allowed")
    # On the raw string: `urlsplit` drops a `#` when nothing follows it.
    if "#" in url:
        raise UrlRejected("fragment_not_allowed")
    # `is None`, not `or`: an explicit port 0 must not become the default.
    if (_DEFAULT_PORTS[parts.scheme] if port is None else port) not in allowed_ports:
        raise UrlRejected("port_not_allowed")
    return parts


def is_public_ip(ip: IPv4Address | IPv6Address) -> bool:
    # `::ffff:127.0.0.1` reaches 127.0.0.1: judge the embedded IPv4.
    if isinstance(ip, IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # `is_global` alone is not enough: it is true for multicast and for some reserved ranges,
    # such as the NAT64 prefix, which can embed a private IPv4 address.
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


async def resolve_host(host: str, port: int) -> list[IPv4Address | IPv6Address]:
    """Every address the system resolver gives for `host`, without blocking the event loop.

    IP literals in any notation the resolver accepts go through the same path.
    """
    try:
        async with asyncio.timeout(DNS_TIMEOUT_SECONDS):
            infos = await asyncio.get_running_loop().getaddrinfo(
                host, port, type=socket.SOCK_STREAM
            )
    # OSError covers `gaierror` and the timeout. UnicodeError: a label that IDNA cannot encode.
    except (OSError, UnicodeError):
        raise UrlRejected("host_not_resolvable") from None
    if not infos:
        raise UrlRejected("host_not_resolvable")
    return [ip_address(info[4][0]) for info in infos]


async def validate_destination_url(
    url: str, *, allow_private: bool, allowed_ports: frozenset[int]
) -> None:
    """Raise `UrlRejected` unless the server may send requests to `url`.

    The resolver is called again by the HTTP client, so a DNS server that changes its answer in
    between is not caught here (DNS rebinding, a gap accepted in ADR-0006).
    """
    parts = check_url_syntax(url, allowed_ports)
    if allow_private:
        return
    port = _DEFAULT_PORTS[parts.scheme] if parts.port is None else parts.port
    addresses = await resolve_host(parts.hostname or "", port)
    # All of them: the HTTP client may connect to any one.
    if not all(is_public_ip(address) for address in addresses):
        raise UrlRejected("non_public_address")
