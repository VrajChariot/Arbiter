import logging
from typing import Any

from tavily import AsyncTavilyClient

from app.ports.web_lookup import WebResult

log = logging.getLogger(__name__)


class TavilyWebLookup:
    """`WebLookup` adapter over Tavily. Errors or a missing key degrade to an empty result list."""

    def __init__(self, *, api_key: str, client: Any = None) -> None:
        self._api_key = api_key
        self._client = client

    def _client_or_create(self) -> Any | None:
        if self._client is None:
            if not self._api_key:
                log.warning("tavily search skipped: TAVILY_API_KEY is not set")
                return None
            self._client = AsyncTavilyClient(api_key=self._api_key)
        return self._client

    async def search(self, query: str, *, max_results: int = 5) -> list[WebResult]:
        client = self._client_or_create()
        if client is None or not query.strip():
            return []
        try:
            response = await client.search(query.strip(), max_results=max_results)
        except Exception:
            log.warning("tavily search failed for query=%r", query, exc_info=True)
            return []
        out: list[WebResult] = []
        for item in response.get("results") or []:
            url = (item.get("url") or "").strip()
            if not url:
                continue
            out.append(
                WebResult(
                    title=(item.get("title") or url).strip(),
                    url=url,
                    snippet=(item.get("content") or "").strip()[:400],
                )
            )
        return out
