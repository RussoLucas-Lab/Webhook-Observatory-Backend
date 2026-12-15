"""Which client sent a request. Used only as a counter key: never stored, never logged."""

from ipaddress import IPv4Address, IPv6Address, ip_address

from starlette.datastructures import Headers
from starlette.types import Scope

UNKNOWN_CLIENT = "unknown"


def _parse(value: str) -> IPv4Address | IPv6Address | None:
    try:
        # Without the IPv6 zone ("fe80::1%eth0"): it is local to whoever wrote it.
        return ip_address(value.strip().partition("%")[0])
    except ValueError:
        return None


def _key(address: IPv4Address | IPv6Address) -> str:
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        # One user usually has a whole /64.
        return f"{IPv6Address((int(address) >> 64) << 64)}/64"
    return str(address)


def client_key(scope: Scope, header: str) -> str:
    """The address in `header`, if it is configured and present exactly once; else the TCP peer.

    `X-Forwarded-For` and friends are written by the client. Only the one header that the proxy in
    front of us is known to overwrite may be configured.
    """
    if header:
        values = Headers(scope=scope).getlist(header)
        if len(values) == 1 and (address := _parse(values[0])) is not None:
            return _key(address)
    client = scope.get("client")
    address = _parse(client[0]) if client else None
    return UNKNOWN_CLIENT if address is None else _key(address)
