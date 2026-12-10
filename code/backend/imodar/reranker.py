"""Optional cross-encoder reranker client (OpenAI/Cohere/llama-server /v1/rerank)."""

from __future__ import annotations

import logging

import httpx

from . import config

logger = logging.getLogger(__name__)


class Reranker:
    """Scores (query, document) pairs jointly via an OpenAI/llama-server /v1/rerank endpoint."""

    def __init__(
        self,
        base_url: str = config.RERANK_URL,
        model: str = config.RERANK_MODEL,
        timeout_s: float = 30.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._http = httpx.Client(base_url=self.base_url, timeout=timeout_s)

    def rerank(self, query: str, documents: list[str], top_n: int | None = None) -> list[tuple[int, float]] | None:
        """Return ``(index, relevance_score)`` pairs sorted descending, or ``None`` if unavailable."""
        if not self.base_url or not documents:
            return None
        payload: dict = {"model": self.model, "query": query, "documents": documents}
        if top_n is not None:
            payload["top_n"] = min(top_n, len(documents))
        try:
            resp = self._http.post("/v1/rerank", json=payload)
            resp.raise_for_status()
            results = resp.json().get("results") or []
            ranked = [
                (int(item["index"]), float(item["relevance_score"]))
                for item in results
                if 0 <= int(item["index"]) < len(documents)
            ]
            ranked.sort(key=lambda pair: pair[1], reverse=True)
            return ranked[:top_n] if top_n is not None else ranked
        except Exception:
            logger.warning(
                "Reranker request failed (%s); falling back to bi-encoder order", self.base_url, exc_info=True
            )
            return None


def get_reranker() -> Reranker | None:
    """Return a configured Reranker when RERANK_URL is set, else None."""
    return Reranker() if config.RERANK_URL else None
