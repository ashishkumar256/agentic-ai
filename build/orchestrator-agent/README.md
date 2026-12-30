# Orchestrator Agent v2

The Orchestrator Agent receives natural-language requests over HTTP or WebSocket, discovers tools from the configured MCP server, and lets the LLM select actions. It currently connects only to Kubernetes MCP.

## Runtime
- Python 3.12
- FastAPI / Uvicorn
- Groq through the OpenAI-compatible async client
- MCP Streamable HTTP client

## Configuration
- `GROQ_API_KEY` (required)
- `GROQ_BASE_URL` (default `https://api.groq.com/openai/v1`)
- `GROQ_MODEL` (default `openai/gpt-oss-120b`)
- `KUBERNETES_MCP_URL` (default `http://k8s-mcp-server:8000/mcp`)
- `MAX_TOOL_ROUNDS` (default 20)
- `MAX_TOOL_RESULT_CHARS` (default 6000)

RAG and GitHub MCP are **temporarily disabled**, not removed from the platform design. They are intentionally absent from this initial runtime configuration and can be integrated later behind optional adapters.

## Interfaces
- `GET /health/live`
- `GET /health/ready`
- `POST /v1/agent/run`
- `WS /ws/chat`, accepting JSON `{"message":"..."}` and raw `y`/`n` for pending approvals.

The WebSocket keeps bounded user/assistant history. Tool transcripts are scoped to a run to avoid carrying large diagnostic outputs into unrelated requests. Approval is handled concurrently with the agent task so raw y/n replies are received while execution is paused.

## Safety and planning
The system prompt asks the model to batch independent read-only context gathering, plan after observing facts, adapt to errors, and verify the outcome. The application enforces approval for tools not named `get_*` or `list_*`. This initial classification is deliberately conservative but should be replaced by MCP tool annotations / an explicit policy registry before introducing additional MCP servers.

## Development
Build context: `build/orchestrator-agent`. Image tag used by the v2 Helm values: `dev_v2`.
