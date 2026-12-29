import httpx

from app.config import settings


class RAGClient:
    async def retrieve(self, question: str) -> list[dict]:
        url = f"{settings.rag_base_url.rstrip('/')}/ask"
        payload = {"question": question, "generate_answer": False, "include_chunks": True}
        async with httpx.AsyncClient(timeout=settings.rag_timeout_seconds) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            data = response.json()
        return data.get("sources") or []
