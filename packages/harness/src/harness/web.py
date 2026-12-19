"""Web search (Serper) and HTML-to-text, for the web_search and web_fetch tools."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Protocol

import httpx

SERPER_ENDPOINT = "https://google.serper.dev/search"

_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style|head|noscript|svg)\b.*?</\1>", re.IGNORECASE | re.DOTALL
)
_BLOCK_RE = re.compile(r"</?(p|div|br|li|tr|h[1-6]|section|article|pre)\b[^>]*>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\f\v]+")
_BLANKLINES_RE = re.compile(r"\n\s*\n+")


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str


class SearchClient(Protocol):
    async def search(self, query: str, *, max_results: int) -> list[SearchResult]: ...


class SerperClient:
    """`SearchClient` over Serper's Google search API (one POST per query)."""

    def __init__(self, api_key: str, *, client: httpx.AsyncClient | None = None,
                 timeout: float = 15.0) -> None:
        self._api_key = api_key
        self._client = client
        self._timeout = timeout

    async def search(self, query: str, *, max_results: int) -> list[SearchResult]:
        client = self._client or httpx.AsyncClient(timeout=self._timeout)
        try:
            resp = await client.post(
                SERPER_ENDPOINT,
                json={"q": query, "num": max_results},
                headers={"X-API-KEY": self._api_key, "Content-Type": "application/json"},
            )
            resp.raise_for_status()
            data = resp.json()
        finally:
            if self._client is None:
                await client.aclose()
        return [
            SearchResult(
                title=item.get("title") or item.get("link", "result"),
                url=item.get("link", ""),
                snippet=(item.get("snippet") or "").strip(),
            )
            for item in (data.get("organic") or [])[:max_results]
        ]


def html_to_text(markup: str) -> str:
    """Reduce HTML to readable text: drop scripts and styles, keep block breaks."""
    text = _SCRIPT_STYLE_RE.sub(" ", markup)
    text = _BLOCK_RE.sub("\n", text)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = _WS_RE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    return _BLANKLINES_RE.sub("\n\n", text).strip()
