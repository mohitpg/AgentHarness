"""web_search and web_fetch."""

from __future__ import annotations

import json
from typing import Any

import httpx

from harness.netguard import BlockedURLError, guarded_get
from harness.tools.base import Tool, ToolContext, ToolResult, clip
from harness.web import html_to_text

DEFAULT_RESULTS = 5
DEFAULT_FETCH_CHARS = 20_000


class WebSearchTool(Tool):
    name = "web_search"
    description = (
        "Search the web. Returns titles, URLs and snippets; use web_fetch to read a page. "
        "Cite the URLs you rely on."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "The search query."},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.search is None:
            return ToolResult("Web search is not configured (SERPER_API_KEY is unset).", True)
        query = str(args.get("query") or "").strip()
        if not query:
            return ToolResult("query is required", True)
        limit = int(args.get("max_results") or DEFAULT_RESULTS)
        results = await ctx.search.search(query, max_results=max(1, min(limit, 10)))
        if not results:
            return ToolResult("No results.")
        lines = [
            f"[{i}] {r.title}\n{r.url}\n{r.snippet}" for i, r in enumerate(results, start=1)
        ]
        return ToolResult("\n\n".join(lines))


class WebFetchTool(Tool):
    name = "web_fetch"
    description = (
        "Fetch a public web page and return its readable text. Only http(s) URLs on the "
        "public internet are allowed."
    )
    parameters = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "The http(s) URL to fetch."},
            "max_chars": {"type": "integer", "minimum": 500, "maximum": 100_000},
        },
        "required": ["url"],
        "additionalProperties": False,
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        url = str(args.get("url") or "").strip()
        max_chars = int(args.get("max_chars") or DEFAULT_FETCH_CHARS)
        client = ctx.http or httpx.AsyncClient(timeout=20)
        try:
            page = await guarded_get(url, client=client)
        except BlockedURLError as exc:
            return ToolResult(f"Blocked: {exc}", True)
        except httpx.HTTPStatusError as exc:
            return ToolResult(f"HTTP {exc.response.status_code} for {url}", True)
        except httpx.HTTPError as exc:
            return ToolResult(f"Fetch failed: {exc}", True)
        finally:
            if ctx.http is None:
                await client.aclose()

        kind = page.content_type.split(";", 1)[0].strip().lower()
        if kind in ("text/html", "application/xhtml+xml") or not kind:
            body = html_to_text(page.text)
        elif kind.startswith("text/") or kind in ("application/json", "application/xml"):
            body = page.text
            if kind == "application/json":
                try:
                    body = json.dumps(json.loads(body), indent=2)
                except ValueError:
                    pass
        else:
            return ToolResult(f"Unsupported content type {kind!r} at {page.url}", True)
        header = f"URL: {page.url}\n\n"
        return ToolResult(header + clip(body, max_chars))
