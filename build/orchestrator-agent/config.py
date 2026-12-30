from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "agentic-ai"
    environment: str = "development"
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "openai/gpt-oss-120b"
    groq_temperature: float = 0.1
    groq_max_tokens: int = 8192
    rag_base_url: str = "http://retrieval:8000"
    rag_timeout_seconds: float = 30.0
    kubernetes_mcp_url: str = "http://k8s-mcp-server:8001/mcp"
    github_mcp_url: str = "http://github-mcp-server:8082/mcp"
    active_mcp_servers: list[str] = ["kubernetes"]
    mcp_timeout_seconds: float = 60.0
    agent_max_tool_result_chars: int = 6000
    agent_max_context_chars: int = 12000


settings = Settings()
