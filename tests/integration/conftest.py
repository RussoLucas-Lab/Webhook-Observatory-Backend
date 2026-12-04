from ipaddress import IPv4Address, IPv6Address, ip_address

import pytest

from app import url_safety

PUBLIC_IP = "93.184.215.14"
DNS_TABLE = {
    "hooks.example.com": [PUBLIC_IP],
    "internal.example.com": ["10.1.2.3"],
    "mixed.example.com": [PUBLIC_IP, "10.0.0.7"],
    "localhost": ["127.0.0.1"],
}


@pytest.fixture
def fake_dns(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace DNS with a fixed table. Returns the list of hosts that were looked up."""
    real_resolve = url_safety.resolve_host
    looked_up: list[str] = []

    async def resolve(host: str, port: int) -> list[IPv4Address | IPv6Address]:
        looked_up.append(host)
        if host in DNS_TABLE:
            return [ip_address(address) for address in DNS_TABLE[host]]
        # IP literals, in any notation, need no network: let the real resolver read them.
        if ":" in host or host.replace(".", "").replace("x", "").isdigit():
            return await real_resolve(host, port)
        raise url_safety.UrlRejected("host_not_resolvable")

    monkeypatch.setattr(url_safety, "resolve_host", resolve)
    return looked_up
