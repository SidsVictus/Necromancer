"""Rate-limit keys for IPv4 visitors that arrive written as IPv6 (::ffff:a.b.c.d).

A server listening on a dual-stack socket sees every IPv4 visitor that way.
All of those addresses sit inside one /64, so grouping them like real IPv6
would put every IPv4 visitor in a single bucket.
"""
from test_api_fixtures import *  # noqa: F401,F403
from test_api_fixtures import client_for

from necromancer.api.net import client_ip, visitor_key


def test_mapped_ipv4_gets_the_plain_ipv4_key():
    assert visitor_key("::ffff:203.0.113.7") == visitor_key("203.0.113.7") == "203.0.113.7"
    assert visitor_key("::FFFF:cb00:7107") == "203.0.113.7"  # the same address, spelled in hex


def test_two_mapped_ipv4_visitors_get_different_keys():
    assert visitor_key("::ffff:203.0.113.7") != visitor_key("::ffff:203.0.113.8")
    assert visitor_key("::ffff:10.0.0.1") != visitor_key("::ffff:192.168.0.1")


def test_real_ipv6_is_still_grouped_by_64():
    assert visitor_key("2001:db8:1:2:aaaa::1") == visitor_key("2001:db8:1:2:bbbb::2") == "2001:db8:1:2::"
    assert visitor_key("2001:db8:1:2::1") != visitor_key("2001:db8:1:3::1")
    assert visitor_key("::1") == "::"


def test_other_keys_are_unchanged():
    assert visitor_key("198.51.100.4") == "198.51.100.4"
    assert visitor_key("unknown") == "unknown"
    assert visitor_key("testclient") == "testclient"


def test_socket_peer_written_as_mapped_ipv4_is_keyed_as_ipv4():
    scope = {"client": ("::ffff:203.0.113.7", 5555), "headers": []}
    assert visitor_key(client_ip(scope, 0)) == "203.0.113.7"


def test_mapped_visitors_do_not_share_one_rate_limit(build, fakes, monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    app = build(api_rate_limit_per_minute=1, rate_clock=lambda: 0.0)
    c = client_for(app)
    assert c.get("/api/stats", headers={"X-Forwarded-For": "::ffff:1.1.1.1"}).status_code == 200
    # A different IPv4 visitor must not find the first one's bucket empty.
    assert c.get("/api/stats", headers={"X-Forwarded-For": "::ffff:2.2.2.2"}).status_code == 200
    # The same visitor, written either way, is one visitor.
    assert c.get("/api/stats", headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 429
    assert c.get("/api/stats", headers={"X-Forwarded-For": "::ffff:2.2.2.2"}).status_code == 429
