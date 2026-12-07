"""Who is asking: the visitor's address, for rate limits, never for logs.

``TRUST_PROXY`` (environment variable, read here): blank or 0 means use the
socket address and ignore X-Forwarded-For, which anyone can forge. Set it to
the number of reverse proxies in front of the server (``1`` for a single
nginx or Caddy) to take the address that many hops from the right of
X-Forwarded-For. ``true``/``yes`` mean 1.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import secrets

_SALT = secrets.token_bytes(16)  # new per process, so log hashes cannot be joined across restarts


def trusted_hops(value: str | None = None) -> int:
    raw = (os.environ.get("TRUST_PROXY", "") if value is None else value).strip().lower()
    if raw in ("", "0", "false", "no", "off"):
        return 0
    if raw in ("true", "yes", "on"):
        return 1
    try:
        return max(0, min(int(raw), 10))
    except ValueError:
        return 0


def client_ip(scope, hops: int) -> str:
    peer = (scope.get("client") or ("unknown", 0))[0] or "unknown"
    if hops <= 0:
        return peer
    # Every X-Forwarded-For line, in order: several lines mean the same as one
    # joined with commas. A proxy that adds a line of its own leaves a forged
    # line from the visitor first, so reading only the first would trust it.
    forwarded = ",".join(
        value.decode("latin-1") for name, value in scope.get("headers") or () if name == b"x-forwarded-for"
    )
    chain = [p.strip() for p in forwarded.split(",") if p.strip()]
    if len(chain) < hops:
        return peer
    candidate = chain[-hops]
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return peer


def visitor_key(ip: str) -> str:
    """Rate-limit key. IPv6 is grouped by /64, which is what one household gets.

    An IPv4 visitor written as IPv6 (``::ffff:a.b.c.d``, which is how a
    dual-stack socket reports them) is keyed by the IPv4 address: all of those
    share one /64, so grouping them would put every IPv4 visitor in one bucket.
    """
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if addr.version == 6 and addr.ipv4_mapped is not None:
        return str(addr.ipv4_mapped)
    if addr.version == 6:
        return str(ipaddress.ip_network(f"{addr}/64", strict=False).network_address)
    return str(addr)


def visitor_tag(ip: str) -> str:
    """A short, salted, one-way tag for logs: lets you see one noisy visitor, not who they are."""
    return hmac.new(_SALT, ip.encode(), hashlib.sha256).hexdigest()[:8]
