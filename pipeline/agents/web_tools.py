"""Web tools for agents that run on open models (no MCP): Firecrawl REST API v2, called by code.

The Claude runner uses the Firecrawl MCP server instead. Both give Agents 01/02 the same two abilities:
search the web and scrape a page.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Protocol

MAX_PAGE_CHARS = 20_000


class WebTools(Protocol):
    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]: ...
    def scrape(self, url: str) -> str: ...


class FirecrawlWebTools:
    def __init__(self, api_key: str | None = None, base_url: str = "https://api.firecrawl.dev/v2", timeout: float = 90):
        self.key = api_key if api_key is not None else os.environ.get("FIRECRAWL_API_KEY", "")
        self.base, self.timeout = base_url.rstrip("/"), timeout

    def _post(self, endpoint: str, body: dict) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.key and self.key != "proxy-injected":
            headers["Authorization"] = f"Bearer {self.key}"
        req = urllib.request.Request(self.base + endpoint, data=json.dumps(body).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return {"success": False, "error": f"HTTP {exc.code}: {exc.read()[:300].decode(errors='replace')}"}
        except (urllib.error.URLError, TimeoutError) as exc:
            return {"success": False, "error": f"{type(exc).__name__}: {exc}"}

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        res = self._post("/search", {"query": query, "limit": max(1, min(int(limit), 10))})
        if not res.get("success"):
            return [{"error": res.get("error", "search failed")}]
        return [{"url": r.get("url"), "title": r.get("title"), "description": (r.get("description") or "")[:1500]}
                for r in (res.get("data") or {}).get("web", [])]

    def scrape(self, url: str) -> str:
        res = self._post("/scrape", {"url": url, "formats": ["markdown"], "onlyMainContent": True, "maxAge": 0})
        if not res.get("success"):
            return f"ERROR: {res.get('error', 'scrape failed')}"
        return ((res.get("data") or {}).get("markdown") or "")[:MAX_PAGE_CHARS]


TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "web_search", "description": "Search the web. Returns url, title and a short description per result.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer", "description": "1-10, default 5"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "web_scrape", "description": "Fetch one page as markdown (JavaScript rendered). Cite its URL as a source.",
        "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}},
]


def run_tool(web: WebTools, name: str, args: dict[str, Any]) -> str:
    if name == "web_search":
        return json.dumps(web.search(args.get("query", ""), args.get("limit", 5)), ensure_ascii=False)
    if name == "web_scrape":
        return web.scrape(args.get("url", ""))
    return f"ERROR: unknown tool {name}"
