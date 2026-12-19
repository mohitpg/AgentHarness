"""
The shared URL guard: agent-driven HTTP must only reach the public internet.

`check_url` rejects anything that isn't http(s), and any host that is, or
resolves to, a non-public address: loopback, private ranges, link-local (which
includes the 169.254.169.254 cloud metadata endpoint), carrier-grade NAT,
multicast and reserved space. `guarded_get` follows redirects itself and runs
the check on every hop, so a public URL can't bounce the request inside.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

_BLOCKED_HOSTS = frozenset({"localhost", "metadata", "metadata.google.internal"})
MAX_REDIRECTS = 5
USER_AGENT = "AgentHarness/0.1 (+web_fetch)"


class BlockedURLError(ValueError):
    """The URL points somewhere agents may not go."""


def _is_public(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


async def _resolve(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    )
    return [ipaddress.ip_address(info[4][0].split("%", 1)[0]) for info in infos]


async def check_url(url: str) -> None:
    """Raise `BlockedURLError` unless ``url`` is http(s) to a public address."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise BlockedURLError(f"only http and https URLs are allowed, not {parts.scheme!r}")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise BlockedURLError("URL has no host")
    if host in _BLOCKED_HOSTS or host.endswith(".localhost") or host.endswith(".internal"):
        raise BlockedURLError(f"{host} is not a public host")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise BlockedURLError("invalid port") from exc
    try:
        addrs = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            addrs = await _resolve(host, port)
        except OSError as exc:
            raise BlockedURLError(f"could not resolve {host}") from exc
    if not addrs:
        raise BlockedURLError(f"could not resolve {host}")
    for addr in addrs:
        if not _is_public(addr):
            raise BlockedURLError(f"{host} resolves to a non-public address ({addr})")


@dataclass
class FetchedPage:
    url: str  # after redirects
    status: int
    content_type: str
    text: str
    truncated: bool


async def guarded_get(
    url: str,
    *,
    client: httpx.AsyncClient,
    max_bytes: int = 2_000_000,
) -> FetchedPage:
    """GET ``url``, re-checking every redirect hop, reading at most ``max_bytes``."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        await check_url(current)
        async with client.stream(
            "GET", current, headers={"User-Agent": USER_AGENT}, follow_redirects=False
        ) as resp:
            if resp.is_redirect:
                location = resp.headers.get("location")
                if not location:
                    raise httpx.HTTPStatusError(
                        "redirect without Location", request=resp.request, response=resp
                    )
                current = urljoin(current, location)
                continue
            resp.raise_for_status()
            body = bytearray()
            truncated = False
            async for piece in resp.aiter_bytes():
                body.extend(piece)
                if len(body) >= max_bytes:
                    truncated = True
                    del body[max_bytes:]
                    break
            encoding = resp.encoding or "utf-8"
            return FetchedPage(
                url=current,
                status=resp.status_code,
                content_type=resp.headers.get("content-type", ""),
                text=bytes(body).decode(encoding, errors="replace"),
                truncated=truncated,
            )
    raise BlockedURLError(f"more than {MAX_REDIRECTS} redirects")
