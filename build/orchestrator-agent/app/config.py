from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "openai/gpt-oss-120b"
    groq_max_tokens: int = 4096
    groq_temperature: float = 0.1
    kubernetes_mcp_url: str = "http://k8s-mcp-server:8001/mcp"
    mcp_timeout_seconds: int = 30
    mcp_waiter_timeout_seconds: int = 150
    rag_enabled: bool = False
    rag_url: str = ""
    rag_timeout_seconds: int = 30
    rag_top_k: int = 5
    max_tool_rounds: int = 20
    max_tool_result_chars: int = 6000
    max_history_messages: int = 24
    max_message_chars: int = 12000

settings = Settings()
