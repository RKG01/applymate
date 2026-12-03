"""SSRF checks. Call this on the original URL and on every redirect target."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_PORTS = {80, 443}


class SSRFError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def _addresses(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFError("dns lookup failed") from exc
    found: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        found.append(ipaddress.ip_address(info[4][0]))
    if not found:
        raise SSRFError("dns lookup failed")
    return found


def check_url(url: str) -> str:
    """Return the URL if it is safe to request. Raise SSRFError otherwise."""
    try:
        parsed = urlsplit(url.strip())
    except ValueError as exc:
        raise SSRFError("invalid URL") from exc
    if parsed.scheme not in ALLOWED_SCHEMES:
        raise SSRFError("scheme not allowed")
    if parsed.username or parsed.password:
        raise SSRFError("credentials in url")
    host = parsed.hostname
    if not host:
        raise SSRFError("missing host")
    try:
        port = parsed.port
    except ValueError as exc:
        raise SSRFError("invalid port") from exc
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    if port not in ALLOWED_PORTS:
        raise SSRFError("port not allowed")
    for ip in _addresses(host, port):
        if _blocked(ip):
            raise SSRFError(f"blocked address {ip}")
    return url
