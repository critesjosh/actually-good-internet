"""Minimal SSRF guard for user-supplied URLs.

In a Worker, outbound fetch cannot reach private networks anyway, but the same
code also runs locally, so we check literal hosts here. DNS-rebinding checks
belong in the production fetcher.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

_BLOCKED_HOSTS = {"localhost", "metadata.google.internal"}


def check_public_url(url: str) -> str | None:
    """Return a reason string if the URL must not be fetched, else None."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return f"scheme {parts.scheme!r} not allowed"
    host = (parts.hostname or "").lower()
    if not host or host in _BLOCKED_HOSTS or host.endswith(".local") or host.endswith(".internal"):
        return f"host {host!r} not allowed"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
        return f"address {host} is not public"
    return None
