"""The shared URL guard and the redirect-checking fetch."""

from __future__ import annotations

import ipaddress

import httpx
import pytest
from harness import netguard
from harness.netguard import BlockedURLError, check_url, guarded_get


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/x",
        "http://localhost:8000/",
        "http://127.0.0.1/",
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://172.16.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://0.0.0.0/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://api.default.svc.cluster.internal/",
        "http:///nohost",
    ],
)
async def test_blocks_non_public_targets(url: str) -> None:
    with pytest.raises(BlockedURLError):
        await check_url(url)


async def test_blocks_names_that_resolve_inside(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str, port: int):  # type: ignore[no-untyped-def]
        return [ipaddress.ip_address("10.1.2.3")]

    monkeypatch.setattr(netguard, "_resolve", resolve)
    with pytest.raises(BlockedURLError, match="non-public"):
        await check_url("https://sneaky.example.com/")


async def test_allows_public_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str, port: int):  # type: ignore[no-untyped-def]
        return [ipaddress.ip_address("93.184.216.34")]

    monkeypatch.setattr(netguard, "_resolve", resolve)
    await check_url("https://example.com/page")
    await check_url("http://8.8.8.8/")


async def test_every_redirect_hop_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str, port: int):  # type: ignore[no-untyped-def]
        return [ipaddress.ip_address("93.184.216.34")]

    monkeypatch.setattr(netguard, "_resolve", resolve)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BlockedURLError):
            await guarded_get("https://example.com/start", client=client)


async def test_follows_public_redirects_and_caps_size(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str, port: int):  # type: ignore[no-untyped-def]
        return [ipaddress.ip_address("93.184.216.34")]

    monkeypatch.setattr(netguard, "_resolve", resolve)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(301, headers={"location": "/final"})
        return httpx.Response(200, text="x" * 5000, headers={"content-type": "text/plain"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        page = await guarded_get("https://example.com/start", client=client, max_bytes=100)
    assert page.url == "https://example.com/final"
    assert page.truncated and len(page.text) == 100
