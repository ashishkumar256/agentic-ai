import logging
import time
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger("orchestrator-agent")


class RAGClient:
    """Adapter for RAG services implementing the platform /ask contract."""

    def __init__(self, base_url: str, timeout_seconds: int = 30, top_k: int = 5):
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.top_k = top_k
        self.endpoint_host = urlsplit(self.base_url).hostname or "configured-endpoint"
        self.client = httpx.AsyncClient(base_url=self.base_url, timeout=timeout_seconds)

    async def _request(self, method: str, path: str, *, operation: str, **kwargs):
        started = time.monotonic()
        try:
            response = await self.client.request(method, path, **kwargs)
            response.raise_for_status()
            return response
        except Exception as exc:
            logger.exception(
                "service_request_failed service=rag operation=%s endpoint=%s "
                "timeout_seconds=%d duration_ms=%d error_type=%s reason=%s",
                operation, self.endpoint_host, self.timeout_seconds,
                int((time.monotonic() - started) * 1000), type(exc).__name__, str(exc),
            )
            raise

    async def check_ready(self) -> None:
        await self._request("GET", "/health/ready", operation="readiness_check")

    async def retrieve(self, question: str) -> list[dict]:
        response = await self._request(
            "POST", "/ask", operation="retrieve",
            json={
                "question": question,
                "top_k": self.top_k,
                "include_chunks": True,
                "generate_answer": False,
            },
        )
        payload = response.json()
        sources = payload.get("sources") or []
        if not isinstance(sources, list):
            raise ValueError("RAG /ask response field 'sources' must be a list")
        return [item for item in sources if isinstance(item, dict) and item.get("text")]
