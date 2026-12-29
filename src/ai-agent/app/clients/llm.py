from openai import AsyncOpenAI

from app.config import settings


class LLMClient:
    def __init__(self) -> None:
        self.client = AsyncOpenAI(
            api_key=settings.groq_api_key,
            base_url=settings.groq_base_url,
            timeout=90.0,
            max_retries=2,
        )

    async def complete(self, messages: list[dict], tools: list[dict]):
        return await self.client.chat.completions.create(
            model=settings.groq_model,
            messages=messages,
            tools=tools or None,
            tool_choice="auto" if tools else "none",
            temperature=settings.groq_temperature,
            max_tokens=settings.groq_max_tokens,
        )
