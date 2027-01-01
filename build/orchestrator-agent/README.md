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
- `MCP_TIMEOUT_SECONDS` (default 30; Streamable HTTP connection/request timeout)
- `MCP_WAITER_TIMEOUT_SECONDS` (default 150; read timeout for Deployment/StatefulSet wait tools, above their 120-second deadline)
- `MAX_TOOL_ROUNDS` (default 20)
- `MAX_TOOL_RESULT_CHARS` (default 6000)

RAG and GitHub MCP are **temporarily disabled**, not removed from the platform design. They are intentionally absent from this runtime: no RAG client or RAG workflow node is currently constructed, so there is no RAG endpoint lookup or connection attempt. A RAG feature flag will be introduced together with the optional adapter and workflow wiring, rather than exposing a flag that does not control execution.

## Service connection diagnostics

Connection and request failures are logged with structured key/value context identifying the integration and operation. Examples include `service=groq operation=chat_completion` and `service=kubernetes-mcp operation=connect_and_discover_tools` or `call_tool`. Logs include endpoint host (never credentials or URL user-info), elapsed time, configured timeout where applicable, exception class, and concise reason. Full tracebacks remain in server logs; API/WebSocket errors are returned to the caller. HTTP response errors, timeouts, and DNS/connection errors retain their original exception types and causes rather than being relabeled as one generic connection failure. API keys, authorization headers, and request secrets must never be logged.

## Interfaces
- `GET /health/live`
- `GET /health/ready`
- `POST /v1/agent/run`
- `WS /ws/chat`, accepting JSON `{"message":"..."}` and raw `y`/`n` for pending approvals.

The WebSocket keeps bounded user/assistant history. Tool transcripts are scoped to a run to avoid carrying large diagnostic outputs into unrelated requests. Approval is handled concurrently with the agent task so raw y/n replies are received while execution is paused. Deployment and StatefulSet wait tools stream each real Kubernetes poll through MCP progress notifications; the orchestrator forwards poll number and replica/generation counts as WebSocket status frames. Wait results include both `elapsed_seconds` and `waited_seconds`, and the WebSocket displays the final outcome with the total wait duration. MCP SDK timeout values are passed as `datetime.timedelta` values.

## Safety and planning
The system prompt asks the model to batch independent read-only context gathering, plan after observing facts, adapt to errors, and verify the outcome. The application enforces approval for state-changing tools. `get_*`, `list_*`, `wait_for_deployment`, and `wait_for_statefulset` are read-only and do not require approval. This initial classification is deliberately conservative but should be replaced by MCP tool annotations / an explicit policy registry before introducing additional MCP servers.

## Development
Build context: `build/orchestrator-agent`. Image tag used by the v2 Helm values: `dev_v2`.

The chat UI displays each actual Deployment/StatefulSet readiness poll as it arrives, including elapsed time, replica counts, generation status, and continue/break reason. The waiter also returns `poll_history`; if no live MCP progress notifications arrive, the WebSocket layer replays that recorded history so no poll is omitted from the conversation.

For interactive WebSocket sessions, the Orchestrator performs workload readiness checks as individual `get_sts` / `get_deploy` MCP reads. It sends each completed poll to the browser immediately before waiting for the next interval. This deliberately avoids relying on MCP transport progress notifications, which may be delivered in a batch by some streamable-HTTP paths. The final waiter result still includes the full `poll_history`.
