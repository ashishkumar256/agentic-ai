from openai import AsyncOpenAI

from app.config import settings


class LLMClient:
    def __init__(self) -> None:
        self.client: AsyncOpenAI | None = None

    def _get_client(self) -> AsyncOpenAI:
        if not settings.groq_api_key:
            raise RuntimeError("GROQ_API_KEY is not configured")
        if self.client is None:
            self.client = AsyncOpenAI(
                api_key=settings.groq_api_key,
                base_url=settings.groq_base_url,
                timeout=90.0,
                max_retries=2,
            )
        return self.client

    async def complete(self, messages: list[dict], tools: list[dict]):
        return await self._get_client().chat.completions.create(
            model=settings.groq_model,
            messages=messages,
            tools=tools or None,
            tool_choice="auto" if tools else "none",
            temperature=settings.groq_temperature,
            max_tokens=settings.groq_max_tokens,
        )
