"""Knowledge-base search through the Nest API (`POST /api/kb/search`).

Mirrors `KbSearchResponseSchema` in packages/shared/src/kb.ts. The API holds
the AWS credentials and returns only public, active articles. It takes the
web search token and caller header.
"""

import os

import httpx
from pydantic import BaseModel

from .otel_context import inject_trace_context
from .search_client import SEARCH_CLIENT_HEADER, SearchNotConfiguredError


class KbArticle(BaseModel):
    articleId: str
    title: str
    text: str
    score: float


class KbSearchResponse(BaseModel):
    query: str
    results: list[KbArticle]


class KbClient:
    def __init__(self, base_url: str, token: str | None, *, timeout: float = 10.0) -> None:
        self._token = token
        headers = {SEARCH_CLIENT_HEADER: "parlant"}
        if token:
            headers["authorization"] = f"Bearer {token}"
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers=headers,
            timeout=timeout,
            event_hooks={"request": [inject_trace_context]},
        )

    @classmethod
    def from_env(cls) -> "KbClient":
        return cls(
            os.environ.get("INTAKE_API_URL", "http://localhost:3000"),
            os.environ.get("SEARCH_API_TOKEN") or None,
        )

    async def search(self, query: str, max_results: int = 5) -> KbSearchResponse:
        if not self._token:
            raise SearchNotConfiguredError("SEARCH_API_TOKEN is not set")
        res = await self._http.post(
            "/api/kb/search", json={"query": query[:1000], "maxResults": max_results}
        )
        res.raise_for_status()
        return KbSearchResponse.model_validate(res.json())
