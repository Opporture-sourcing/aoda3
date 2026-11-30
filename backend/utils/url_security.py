"""URL validation and SSRF protection.

Two layers protect against Server-Side Request Forgery:

1. ``validate_target_url`` – applied to the user-submitted URL and every crawled URL: only
   http/https, no credentials, allowed ports only, hostname must resolve exclusively to public
   (globally routable) IP addresses, known metadata hostnames are rejected.
2. ``backend.services.egress_proxy`` – every browser process (Playwright, Puppeteer, Lighthouse,
   Accessibility Insights) is forced through a local filtering proxy which re-checks the
   destination IP for *every* request, including sub-resources and redirects, and connects to the
   exact IP it validated (defeats DNS rebinding).
"""
from __future__ import annotations

import ipaddress
import socket
from typing import Iterable
from urllib.parse import urlsplit, urlunsplit

from backend.config import settings

BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
    "instance-data.ec2.internal",
    "metadata.azure.com",
    "kubernetes.default",
    "kubernetes.default.svc",
}
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain", ".home.arpa", ".svc", ".cluster.local")

# Explicit metadata endpoints (also covered by the non-global check, listed for clarity).
METADATA_IPS = {
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("169.254.170.2"),
    ipaddress.ip_address("100.100.100.200"),
    ipaddress.ip_address("fd00:ec2::254"),
}


class UnsafeURLError(ValueError):
    """Raised when a URL is not allowed to be scanned."""


def is_public_ip(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv6Address) and ip.sixtofour is not None:
        ip = ip.sixtofour
    if ip in METADATA_IPS:
        return False
    return bool(ip.is_global) and not (
        ip.is_multicast or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified
    )


def ip_allowed(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str.split("%", 1)[0])
    except ValueError:
        return False
    if settings.allow_private_targets:
        return True
    return is_public_ip(ip)


def hostname_allowed(host: str) -> bool:
    if settings.allow_private_targets:
        return True
    h = host.lower().rstrip(".")
    if h in BLOCKED_HOSTNAMES or h.endswith(BLOCKED_SUFFIXES):
        return False
    return True


def resolve_host(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeURLError(f"Host '{host}' could not be resolved") from exc
    return sorted({info[4][0] for info in infos})


def check_resolved_ips(host: str, ips: Iterable[str]) -> None:
    ips = list(ips)
    if not ips:
        raise UnsafeURLError(f"Host '{host}' did not resolve to any address")
    bad = [ip for ip in ips if not ip_allowed(ip)]
    if bad:
        raise UnsafeURLError(
            f"Host '{host}' resolves to a private, loopback, link-local or reserved address; "
            "scanning internal networks is not permitted"
        )


def normalize_url(url: str) -> str:
    """Canonical form used for duplicate detection and crawling."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower().rstrip(".")
    port = parts.port
    netloc = host
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"
    path = parts.path or "/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def validate_target_url(url: str, *, resolve: bool = True) -> str:
    """Validate a URL for scanning and return its normalised form. Raises UnsafeURLError."""
    if not url or len(url) > 2048:
        raise UnsafeURLError("URL is empty or too long")
    if any(c in url for c in ("\n", "\r", "\t", " ", "\\")):
        raise UnsafeURLError("URL contains illegal whitespace or backslash characters")
    parts = urlsplit(url.strip())
    if parts.scheme.lower() not in ("http", "https"):
        raise UnsafeURLError("Only http:// and https:// URLs are allowed")
    if parts.username or parts.password:
        raise UnsafeURLError("URLs containing credentials are not allowed")
    host = parts.hostname
    if not host:
        raise UnsafeURLError("URL has no hostname")
    try:
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except ValueError as exc:
        raise UnsafeURLError("Invalid port") from exc
    if not settings.allow_private_targets and port not in settings.allowed_ports:
        raise UnsafeURLError(f"Port {port} is not permitted")
    if not hostname_allowed(host):
        raise UnsafeURLError(f"Host '{host}' is not permitted")

    # Literal IP address in the URL.
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        check_resolved_ips(host, [str(literal)])
    elif resolve:
        check_resolved_ips(host, resolve_host(host, port))
    return normalize_url(url)


def same_site(url_a: str, url_b: str) -> bool:
    """True when both URLs share a host (ignoring a leading 'www.')."""
    def host(u: str) -> str:
        h = (urlsplit(u).hostname or "").lower()
        return h[4:] if h.startswith("www.") else h

    return host(url_a) == host(url_b)
