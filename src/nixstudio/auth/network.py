"""Who is on the other end: the address a request really comes from.

Behind a reverse proxy the socket's peer is the proxy, and the client is only named in
``X-Forwarded-For``, a header anyone can send. So the header is believed only when the peer is a
proxy the operator listed (``auth_trusted_proxies``), and then only from the right: each proxy
appends the address it saw, so the entries to the right of the first untrusted one were added by
our own proxies, and those to its left may be made up.

An IPv6 client is identified by its /64: one person is routinely given a whole /64, so keying by
the full address would let them rotate through billions of "different" clients.

When the server listens on a unix socket there is no peer address at all, and only the proxy
that owns the socket can connect; ``unix`` in the setting says to trust that.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass

type Network = ipaddress.IPv4Network | ipaddress.IPv6Network
type Address = ipaddress.IPv4Address | ipaddress.IPv6Address

UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Proxies:
    """The reverse proxies whose word about the client is believed."""

    networks: tuple[Network, ...] = ()
    unix: bool = False  # the peer has no address because the socket is a unix one

    def __bool__(self) -> bool:
        return bool(self.networks) or self.unix

    def trusts(self, address: Address | None) -> bool:
        if address is None:
            return self.unix
        return any(address in network for network in self.networks)


def trusted_proxies(value: object) -> Proxies:
    """A setting cast: ``"10.0.0.0/8, 172.16.0.5, unix"`` -> proxies. Empty means none."""
    if isinstance(value, Proxies):
        return value
    if isinstance(value, (list, tuple)):
        parts = [str(item) for item in value]
    else:
        parts = str(value or "").replace(";", ",").split(",")
    networks: list[Network] = []
    unix = False
    for part in (p.strip() for p in parts):
        if not part:
            continue
        if part.lower() == "unix":
            unix = True
            continue
        try:
            networks.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            raise ValueError(
                f"{part!r} is not an address or network (write 10.0.0.0/8, 192.168.1.5 or unix)"
            ) from None
    return Proxies(tuple(networks), unix)


def _parse(text: str) -> Address | None:
    text = text.strip()
    if text.startswith("[") and "]" in text:  # [::1]:443
        text = text[1 : text.index("]")]
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        if text.count(":") == 1:  # 203.0.113.9:5555
            try:
                return ipaddress.ip_address(text.rsplit(":", 1)[0])
            except ValueError:
                return None
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _key(address: Address | None) -> str:
    if address is None:
        return UNKNOWN
    if isinstance(address, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


def client_address(
    peer: str | None, forwarded_for: str | None, trusted: Proxies | None = None
) -> str:
    """The key that stands for this client (see the module note). Never raises: what cannot be
    understood is ``"unknown"``, which is one shared bucket and so the strictest possible."""
    direct = _parse(peer) if peer else None
    proxies = trusted or Proxies()
    if not proxies.trusts(direct):
        return _key(direct)  # nobody vouches for the header: it is only a claim
    hops = [hop for hop in (forwarded_for or "").split(",") if hop.strip()]
    for hop in reversed(hops):
        address = _parse(hop)
        if address is None:
            return _key(direct)  # a proxy of ours would not write this: believe none of it
        if not proxies.trusts(address):
            return _key(address)
    return _key(direct)
