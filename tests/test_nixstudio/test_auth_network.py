"""Who a request really comes from: the address key behind the fair-use limits."""

import ipaddress

import pytest

from nixstudio.auth import Proxies, client_address, trusted_proxies

PROXY = trusted_proxies("10.0.0.0/8, 192.168.1.5")


# -- the setting --------------------------------------------------------------------------
def test_proxies_are_listed_as_addresses_or_networks():
    proxies = trusted_proxies("10.0.0.0/8, 192.168.1.5 ;  2001:db8::/32 ,")
    assert [str(n) for n in proxies.networks] == ["10.0.0.0/8", "192.168.1.5/32", "2001:db8::/32"]
    assert not proxies.unix and bool(proxies)
    for nothing in ("", None, ()):
        assert trusted_proxies(nothing) == Proxies() and not trusted_proxies(nothing)
    assert trusted_proxies(["127.0.0.1", "::1"]) == trusted_proxies("127.0.0.1,::1")
    assert trusted_proxies(proxies) is proxies


@pytest.mark.parametrize("bad", ["10.0.0", "proxy.example.com", "10.0.0.0/33", "1.2.3.4, nope"])
def test_a_proxy_that_is_not_an_address_is_refused_at_start_up_with_a_reason(bad):
    with pytest.raises(ValueError, match="is not an address or network"):
        trusted_proxies(bad)


# -- with no trusted proxy the header is only a claim ---------------------------------------
def test_without_trusted_proxies_the_peer_is_the_client_whatever_the_header_says():
    assert client_address("203.0.113.9", "198.51.100.1, 198.51.100.2") == "203.0.113.9"
    assert client_address("203.0.113.9", "1.1.1.1", trusted_proxies("10.0.0.0/8")) == "203.0.113.9"


def test_an_unusable_peer_is_one_shared_bucket_not_an_error():
    for peer in (None, "", "not an address", "unix:/run/app.sock"):
        assert client_address(peer, "1.2.3.4", PROXY) == "unknown"


# -- a server on a unix socket has no peer address ------------------------------------------
def test_with_unix_trusted_the_proxy_that_owns_the_socket_is_believed():
    socket_proxy = trusted_proxies("unix")
    assert socket_proxy.unix and socket_proxy.networks == () and bool(socket_proxy)
    assert client_address(None, "198.51.100.7", socket_proxy) == "198.51.100.7"
    assert client_address(None, "6.6.6.6, 198.51.100.7", socket_proxy) == "198.51.100.7"
    assert client_address(None, None, socket_proxy) == "unknown"  # nothing to go on


def test_unix_trust_is_not_trust_in_every_address():
    socket_proxy = trusted_proxies("unix")
    assert client_address("203.0.113.9", "1.1.1.1", socket_proxy) == "203.0.113.9"
    assert client_address(None, "198.51.100.7", PROXY) == "unknown"  # unix was not asked for


# -- behind a trusted proxy ---------------------------------------------------------------
def test_a_trusted_proxy_vouches_for_the_address_it_appended():
    assert client_address("10.0.0.2", "198.51.100.7", PROXY) == "198.51.100.7"


def test_what_a_client_makes_up_is_to_the_left_of_what_our_proxy_added():
    forged = "6.6.6.6, 7.7.7.7, 198.51.100.7"  # the client wrote the first two itself
    assert client_address("10.0.0.2", forged, PROXY) == "198.51.100.7"


def test_a_chain_of_our_own_proxies_is_walked_from_the_right():
    assert (
        client_address("10.0.0.2", "198.51.100.7, 10.1.1.1, 192.168.1.5", PROXY) == "198.51.100.7"
    )
    # every hop is ours: the leftmost is as far back as anyone can tell
    assert client_address("10.0.0.2", "10.9.9.9, 10.1.1.1", PROXY) == "10.0.0.2"


def test_a_header_that_our_proxy_would_not_write_is_believed_not_at_all():
    for header in ("garbage", "198.51.100.7, garbage", "", None):
        assert client_address("10.0.0.2", header, PROXY) == "10.0.0.2"


def test_ports_brackets_and_mapped_addresses_are_understood():
    assert client_address("10.0.0.2", "203.0.113.9:51234", PROXY) == "203.0.113.9"
    assert client_address("10.0.0.2", "[2001:db8::1]:443", PROXY).startswith("2001:db8:")
    assert client_address("::ffff:203.0.113.9", None) == "203.0.113.9"
    assert client_address("::ffff:10.0.0.2", "203.0.113.9", PROXY) == "203.0.113.9"


# -- IPv6: a person has a /64 ---------------------------------------------------------------
def test_ipv6_clients_are_told_apart_by_their_64_not_their_full_address():
    one = client_address("2001:db8:1:2:aaaa:bbbb:cccc:dddd", None)
    other = client_address("2001:db8:1:2:1111:2222:3333:4444", None)
    third = client_address("2001:db8:1:3::1", None)
    assert one == other == "2001:db8:1:2::/64" and third != one
    assert ipaddress.ip_network(one).prefixlen == 64
